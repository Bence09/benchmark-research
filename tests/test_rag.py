"""Offline tests for the RAG index payload. No live endpoint, no container.

The embedding endpoint is stubbed (monkeypatched) so ranking logic is tested
deterministically. Endpoint-touching behavior is exercised only via the stub.
"""

import json
import tempfile
import unittest
from pathlib import Path

from benchkit.index_serialize import serialize_rag
from indextool.rag import RagPayload, _cosine
from toolpolicy import load_policy, resolve

FIXTURE_POLICY = Path(__file__).resolve().parent.parent / "conditions" / "config.yaml"


def _fake_embed(vecs_by_text):
    """Return an embed_texts stub that maps known texts to fixed vectors."""

    def stub(texts, **kw):
        out = [vecs_by_text[t] for t in texts]
        return out, len(texts) * 3, 1

    return stub


class TestCosine(unittest.TestCase):
    def test_identical_is_one(self):
        self.assertAlmostEqual(_cosine([1, 2, 3], [1, 2, 3]), 1.0, places=6)

    def test_orthogonal_is_zero(self):
        self.assertAlmostEqual(_cosine([1, 0], [0, 1]), 0.0, places=6)

    def test_ranking_order(self):
        q = [1.0, 0.0]
        self.assertGreater(_cosine(q, [0.9, 0.1]), _cosine(q, [0.1, 0.9]))


class TestRagPayload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "repo"
        (root / "pkg").mkdir(parents=True)
        self.relevant = "def convert_timezone(dt):\n    return dt.astimezone()\n"
        self.other = "def add(a, b):\n    return a + b\n"
        (root / "pkg" / "tz.py").write_text(self.relevant)
        (root / "pkg" / "math.py").write_text(self.other)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def _patched_payload(self):
        import indextool.rag as ragmod

        p = RagPayload(chunk_size=20, chunk_overlap=5)
        # Build embeds chunk contents; query embeds the query. Map by content.
        vecs = {}
        # chunk contents equal file contents here (small files, one chunk each)
        vecs[self.relevant.rstrip("\n")] = [1.0, 0.0]
        vecs[self.other.rstrip("\n")] = [0.0, 1.0]
        vecs["timezone conversion"] = [0.95, 0.05]  # closest to tz.py
        # chunk_repo joins lines without trailing newline; match that
        self._orig = ragmod.embed_texts
        ragmod.embed_texts = _fake_embed(vecs)
        return p

    def test_build_and_query_ranks_relevant_first(self):
        import indextool.rag as ragmod

        p = self._patched_payload()
        try:
            info = p.build(self.root)
            self.assertEqual(info.kind, "rag")
            self.assertEqual(info.embedding_dim, 2)
            self.assertTrue(info.leakage_checks_passed)
            regions = p.query("timezone conversion", top_k=2)
            self.assertEqual(regions[0].path, "pkg/tz.py")  # relevant ranked first
        finally:
            ragmod.embed_texts = self._orig

    def test_serialize_rag_round_trip(self):
        import indextool.rag as ragmod

        p = self._patched_payload()
        try:
            info = p.build(self.root)
            out = Path(self.tmp.name) / "index.json"
            prov = serialize_rag(p, info, out)
            self.assertEqual(prov["kind"], "rag")
            data = json.loads(out.read_text())
            self.assertEqual(data["kind"], "rag")
            self.assertEqual(data["dim"], 2)
            self.assertEqual(len(data["vectors"]), len(data["chunks"]))
        finally:
            ragmod.embed_texts = self._orig

    def test_leakage_guard(self):
        import indextool.rag as ragmod

        (self.root / "benchmark.grading.json").write_text('{"gold":1}')
        p = self._patched_payload()
        try:
            with self.assertRaises(RuntimeError):
                p.build(self.root)
        finally:
            ragmod.embed_texts = self._orig


class TestRagCondition(unittest.TestCase):
    def test_resolves_with_network_allow_and_rag_kind(self):
        p = load_policy(FIXTURE_POLICY)
        eff = resolve(
            p, "baseline_plus_rag", required_capabilities=["grep", "read", "submit"]
        )
        tools = {t["name"]: t for t in eff["tools"]}
        self.assertEqual(tools["index_query"]["payload_kind"], "rag")
        # network overridden from deny to allow
        self.assertEqual(tools["network"]["status"], "present")


if __name__ == "__main__":
    unittest.main()

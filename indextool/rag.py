"""RAG (embedding nearest-neighbour) index payload.

Concrete IndexPayload, kind="rag". Mirrors BM25Payload's structure:
  - build(): chunk the clean repo, batch-embed chunk contents via /v1/embeddings
    (host, prepare time), keep vectors aligned with the chunk table, record
    embedding-build provenance (seconds, tokens, calls)
  - query(): embed the query (one call), pure-Python cosine vs stored vectors top-k.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

from .chunking import chunk_repo
from .contract import BuildInfo, Region
from .embedding import DEFAULT_MODEL, embed_texts

BUILDER_SOURCE_SHA = "indextool.rag.v1"
_LEAKAGE_MARKERS = (".grading.", "grading.json", "grading.jsonl")


class RagPayload:
    kind = "rag"

    def __init__(
        self,
        *,
        chunk_size: int = 80,
        chunk_overlap: int = 20,
        max_chunks: int = 3000,
        max_snippet_bytes: int = 2048,
        model: str = DEFAULT_MODEL,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.max_chunks = max_chunks
        self.max_snippet_bytes = max_snippet_bytes
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self._chunks = []
        self._vectors = []
        self._dim = None

    def build(self, repo_root: Path) -> BuildInfo:
        repo_root = Path(repo_root)
        started = time.monotonic()
        self._chunks = chunk_repo(
            repo_root,
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            max_chunks=self.max_chunks,
        )
        leakage_ok = self._leakage_check(self._chunks)

        vectors, tokens, calls = embed_texts(
            [c.content for c in self._chunks],
            base_url=self.base_url,
            api_key=self.api_key,
            model=self.model,
        )
        self._vectors = vectors
        self._dim = len(vectors[0]) if vectors else None

        index_bytes = sum(len(c.content.encode("utf-8")) for c in self._chunks)
        return BuildInfo(
            kind=self.kind,
            build_seconds=time.monotonic() - started,
            index_bytes=index_bytes,
            input_repo_sha256=_hash_repo(repo_root),
            builder_source_sha=BUILDER_SOURCE_SHA,
            leakage_checks_passed=leakage_ok,
            chunk_count=len(self._chunks),
            embedding_model=self.model,
            embedding_dim=self._dim,
            embedding_tokens=tokens,
            embedding_calls=calls,
        )

    def query(self, text: str, top_k: int) -> list[Region]:
        if not self._vectors or not self._chunks:
            return []
        qvec, _, _ = embed_texts(
            [text], base_url=self.base_url, api_key=self.api_key, model=self.model
        )
        q = qvec[0]
        scored = sorted(
            ((_cosine(q, v), i) for i, v in enumerate(self._vectors)),
            key=lambda x: x[0],
            reverse=True,
        )[:top_k]
        regions: list[Region] = []
        for score, i in scored:
            c = self._chunks[i]
            snippet = c.content.encode("utf-8")[: self.max_snippet_bytes].decode(
                "utf-8", errors="ignore"
            )
            regions.append(
                Region(
                    path=c.path,
                    start=c.start,
                    end=c.end,
                    score=float(score),
                    snippet=snippet,
                )
            )
        return regions

    @staticmethod
    def _leakage_check(chunks) -> bool:
        for c in chunks:
            if any(m in c.path.lower() for m in _LEAKAGE_MARKERS):
                raise RuntimeError(
                    f"leakage: grading artifact entered the index: {c.path}"
                )
        return True


def _cosine(a, b) -> float:
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    return dot / math.sqrt(na * nb) if na and nb else 0.0


def _hash_repo(repo_root: Path) -> str:
    import hashlib

    from .chunking import iter_source_files

    h = hashlib.sha256()
    for p in iter_source_files(repo_root):
        h.update(p.relative_to(repo_root).as_posix().encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            pass
        h.update(b"\0")
    return h.hexdigest()

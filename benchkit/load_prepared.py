"""Load an existing prepared dir into a PreparedTask + BM25 builder.

BM25 builder wraps the payload and the serializer for the coordinator.
"""

from __future__ import annotations

import json
from pathlib import Path

from .contract import PreparedTask
from .prepare_support import line_counts


def load_prepared(prepared_dir, *, top_k: int = 5) -> PreparedTask:
    prepared_dir = Path(prepared_dir).expanduser().absolute()
    task = json.loads((prepared_dir / "task.json").read_text())
    prep = json.loads((prepared_dir / "preparation.json").read_text())
    repo_dir = prepared_dir / "repo"
    grading = prepared_dir / "benchmark.grading.jsonl"
    # line_counts + top_k feed submission validation (adapter.parse_submission).
    prep = {**prep, "line_counts": line_counts(repo_dir), "top_k": top_k}
    return PreparedTask(
        instance_id=task["instance_id"],
        prepared_dir=prepared_dir,
        repo_dir=repo_dir,
        grading_path=grading,
        task=task,
        preparation=prep,
    )


def build_index(repo_dir, serialized_out, kind="bm25", *, force_rebuild=False) -> dict:
    """Coordinator build_index hook: build the payload for `kind`, serialize it.

    General index cache: if a serialized index +
    sidecar already exist for this (repo-content, kind, build-params), reuse them
    and skip the (possibly expensive) build.
    Returns the index.json provenance block, tagged cached:true on a hit.
    """
    import json
    from pathlib import Path as _Path

    from .prepare_support import repo_content_sha256

    serialized_out = _Path(serialized_out)
    meta_path = serialized_out.with_suffix(".meta.json")
    repo_sha = repo_content_sha256(_Path(repo_dir))
    build_params = _build_params(kind)
    key = {"kind": kind, "input_repo_sha256": repo_sha, "build_params": build_params}

    if not force_rebuild and serialized_out.exists() and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, json.JSONDecodeError):
            meta = {}
        cached_key = {
            k: meta.get(k) for k in ("kind", "input_repo_sha256", "build_params")
        }
        if cached_key == key:
            # Valid cache hit: reuse. Preserve original build cost, mark cached so
            # amortized cost reporting stays honest (build paid once, not per run).
            prov = dict(meta.get("provenance") or {})
            prov["cached"] = True
            return prov

    # Miss / mismatch / forced: build fresh and overwrite, then write the sidecar.
    prov = _build_fresh(repo_dir, serialized_out, kind)
    prov["cached"] = False
    meta_path.write_text(json.dumps({**key, "provenance": prov}, indent=2))
    import os as _os

    _os.chmod(meta_path, 0o644)
    return prov


def _build_params(kind: str) -> dict:
    """Build-affecting params for the cache key (NOT query-time params like top_k)."""
    if kind == "rag":
        from indextool.embedding import DEFAULT_MODEL

        return {
            "chunk_size": 80,
            "chunk_overlap": 20,
            "max_chunks": 3000,
            "model": DEFAULT_MODEL,
        }
    return {"chunk_size": 80, "chunk_overlap": 20, "max_chunks": 3000}


def _build_fresh(repo_dir, serialized_out, kind) -> dict:
    from .index_serialize import serialize_bm25, serialize_rag

    if kind == "rag":
        from indextool.rag import RagPayload

        payload = RagPayload()
        info = payload.build(Path(repo_dir))
        return serialize_rag(payload, info, Path(serialized_out))

    from indextool.bm25 import BM25Payload

    payload = BM25Payload()
    info = payload.build(Path(repo_dir))
    return serialize_bm25(payload, info, Path(serialized_out))


def bm25_build_index(repo_dir, serialized_out, kind="bm25") -> dict:
    """Back-compat alias; dispatches via build_index."""
    return build_index(repo_dir, serialized_out, kind)

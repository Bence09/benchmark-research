#!/usr/bin/env python3
"""In-container `index_query` CLI.

Pure stdlib. Mounted read-only into the locked-down container next to a serialized
BM25 index. The agent calls:

    index_query "<query text>" [--top-k N]

It scores chunks against the serialized index, reads snippet text from the mounted
read-only /repo, truncates to the snippet byte cap, and prints the same format the
host-side ToolBoundary renders. The host reconstructs ToolCallRecords from the
trajectory afterward; this script itself has no host callback and no network.

Environment (set by the container spec):
    INDEX_FILE          path to serialized index JSON (read-only mount)
    INDEX_REPO          path to the read-only repo root (default /repo)
    INDEX_MAX_TOP_K     policy top_k limit
    INDEX_MAX_SNIPPET   snippet byte cap
"""

import argparse
import json
import math
import os
from pathlib import Path


def _idf(df_t, n):
    return math.log(1 + (n - df_t + 0.5) / (df_t + 0.5))


def load_index(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def score(index, query_tokens):
    n = index["corpus"]["n"]
    avgdl = index["corpus"]["avgdl"] or 1.0
    k1 = index["params"]["k1"]
    b = index["params"]["b"]
    df = index["df"]
    q = set(query_tokens)
    results = []
    for i, ch in enumerate(index["chunks"]):
        s = 0.0
        dl = ch["len"] or 1
        for term in q:
            tf = ch["tf"].get(term)
            if not tf:
                continue
            s += (
                _idf(df.get(term, 0), n)
                * (tf * (k1 + 1))
                / (tf + k1 * (1 - b + b * dl / avgdl))
            )
        if s > 0:
            results.append((i, s))
    results.sort(key=lambda x: x[1], reverse=True)
    return results


def read_snippet(repo_root, path, start, end, max_bytes):
    f = Path(repo_root) / path
    try:
        lines = f.read_text(errors="ignore").splitlines()
    except OSError:
        return ""
    chunk = "\n".join(lines[start - 1 : end])
    return chunk.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _embed_query(text):
    """Embed one query via the OpenAI-style endpoint (stdlib only). RAG path.

    Uses BME_API_BASE/OPENAI_API_KEY from the container env (the RAG condition
    allows network and forwards these). Model comes from the serialized index.
    """
    import json as _json
    import urllib.request

    base = (os.environ.get("BME_API_BASE") or "").rstrip("/")
    key = os.environ.get("OPENAI_API_KEY")
    model = os.environ.get("INDEX_EMBED_MODEL", "Qwen/Qwen3-Embedding-0.6B")
    if not base or not key:
        raise RuntimeError(
            "RAG query needs BME_API_BASE + OPENAI_API_KEY in the container env"
        )
    req = urllib.request.Request(
        base + "/embeddings",
        data=_json.dumps({"model": model, "input": [text]}).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return _json.load(r)["data"][0]["embedding"]


def _cosine(a, b):
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    return dot / math.sqrt(na * nb) if na and nb else 0.0


def score_rag(index, query):
    """Embed the query and rank chunks by cosine. Returns [(i, score), ...]."""
    qvec = _embed_query(query)
    vectors = index["vectors"]
    results = [(i, _cosine(qvec, v)) for i, v in enumerate(vectors)]
    results.sort(key=lambda x: x[1], reverse=True)
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(prog="index_query", add_help=True)
    ap.add_argument("query")
    ap.add_argument("--top-k", "-k", type=int, default=None)
    args = ap.parse_args(argv)

    index_file = os.environ.get("INDEX_FILE", "/index/index.json")
    repo_root = os.environ.get("INDEX_REPO", "/repo")
    max_top_k = int(os.environ.get("INDEX_MAX_TOP_K", "10"))
    max_snippet = int(os.environ.get("INDEX_MAX_SNIPPET", "2048"))

    query = args.query.strip()
    if not query:
        print("index_query error: empty query")
        return 2
    top_k = min(args.top_k or max_top_k, max_top_k)
    if top_k < 1:
        print("index_query error: --top-k must be >= 1")
        return 2

    index = load_index(index_file)
    try:
        if index.get("kind") == "rag":
            ranked = score_rag(index, query)[:top_k]
        else:
            ranked = score(index, query.split())[:top_k]
    except Exception as exc:  # noqa: BLE001 - report tool errors as observations
        print(f"index_query error: {type(exc).__name__}: {exc}")
        return 1
    if not ranked:
        print("index_query: no results.")
        return 0

    for rank, (i, s) in enumerate(ranked, 1):
        ch = index["chunks"][i]
        print(f"[{rank}] {ch['path']}:{ch['start']}-{ch['end']}  (score={s:.4f})")
        snippet = read_snippet(
            repo_root, ch["path"], ch["start"], ch["end"], max_snippet
        )
        if snippet:
            print(snippet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Standalone RAG retrieval-quality probe just to see how it looks.

Reuses the real chunker so results are representative.
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from indextool.chunking import chunk_repo

MODEL = "Qwen/Qwen3-Embedding-0.6B"


def embed(texts, base, key, batch=64):
    """Batch-embed a list of strings via the OpenAI-style endpoint. Returns vectors."""
    base = base.rstrip("/")
    out = []
    calls = toks = 0
    for i in range(0, len(texts), batch):
        chunk = texts[i : i + batch]
        body = {"model": MODEL, "input": chunk}
        req = urllib.request.Request(
            base + "/embeddings",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.load(r)
        out.extend(e["embedding"] for e in d["data"])
        calls += 1
        toks += (d.get("usage") or {}).get("total_tokens") or 0
    return out, calls, toks


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepared", default="explore-input/django-14792")
    ap.add_argument("--top-k", type=int, default=10)
    ap.add_argument("--max-chunks", type=int, default=3000)
    args = ap.parse_args()

    base = os.environ.get("BME_API_BASE")
    key = os.environ.get("OPENAI_API_KEY")
    if not base or not key:
        raise SystemExit("Set OPENAI_API_KEY and BME_API_BASE first.")

    prep = Path(args.prepared)
    task = json.loads((prep / "task.json").read_text())
    gold = set(
        json.loads((prep / "benchmark.grading.jsonl").read_text())["ground_truth"][
            "read_core_files"
        ]
    )

    chunks = chunk_repo(prep / "repo", max_chunks=args.max_chunks)
    print(f"chunks: {len(chunks)}  (embedding, this costs endpoint calls)")

    t0 = time.monotonic()
    vectors, calls, toks = embed([c.content for c in chunks], base, key)
    build_s = time.monotonic() - t0
    print(
        f"embedded {len(vectors)} chunks in {calls} calls, {toks} tokens, {build_s:.1f}s"
    )

    # query with the raw issue (matching how we first probed BM25)
    issue = task["problem_statement"][:2000]
    qvec, _, _ = embed([issue], base, key)
    qvec = qvec[0]

    scored = sorted(
        ((cosine(qvec, v), i) for i, v in enumerate(vectors)), reverse=True
    )[: args.top_k]

    print("\ngold core files:")
    for g in sorted(gold):
        print("   ", g)
    print(f"\nRAG top-{args.top_k} (by issue text):")
    seen = []
    for score, i in scored:
        c = chunks[i]
        tag = "  <-- GOLD" if c.path in gold else ""
        print(f"   {c.path}:{c.start}-{c.end}  cos={score:.3f}{tag}")
        seen.append(c.path)
    hit = gold & set(seen)
    print(f"\ngold files in top-{args.top_k}: {len(hit)}/{len(gold)} -> {sorted(hit)}")
    print("(BM25 baseline on this task: 1/4 raw-issue, 2/4 code-terms)")


if __name__ == "__main__":
    main()

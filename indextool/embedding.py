"""Pure-stdlib embedding client (no third-party deps).

Used both host-side at build time and inside the locked container at query time.
stdlib only (urllib) so the in-container CLI needs nothing installed in the target image.

OpenAI-compatible POST /v1/embeddings. Batched with retry/backoff so a
single slow/stalled call does not waste a whole build.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request

DEFAULT_MODEL = "Qwen/Qwen3-Embedding-0.6B"


class EmbeddingError(RuntimeError):
    pass


def embed_texts(
    texts,
    *,
    base_url=None,
    api_key=None,
    model=DEFAULT_MODEL,
    batch=64,
    timeout=120,
    retries=3,
):
    """Embed a list of strings. Returns (vectors, total_tokens, num_calls).

    base_url/api_key default to BME_API_BASE/OPENAI_API_KEY from the environment.
    """
    base = (base_url or os.environ.get("BME_API_BASE") or "").rstrip("/")
    key = api_key or os.environ.get("OPENAI_API_KEY")
    if not base or not key:
        raise EmbeddingError(
            "BME_API_BASE and OPENAI_API_KEY must be set for embedding."
        )

    vectors = []
    total_tokens = 0
    calls = 0
    for i in range(0, len(texts), batch):
        payload = {"model": model, "input": texts[i : i + batch]}
        data = _post_with_retry(base + "/embeddings", payload, key, timeout, retries)
        # keep server order
        for item in sorted(data["data"], key=lambda e: e.get("index", 0)):
            vectors.append(item["embedding"])
        total_tokens += (data.get("usage") or {}).get("total_tokens") or 0
        calls += 1
    return vectors, total_tokens, calls


def _post_with_retry(url, payload, key, timeout, retries):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode(),
                headers={
                    "Authorization": "Bearer " + key,
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception as exc:  # noqa: BLE001 - retry transient endpoint/network errors
            last = exc
            if attempt < retries - 1:
                time.sleep(2**attempt)  # 1s, 2s, 4s backoff
    raise EmbeddingError(f"embedding request failed after {retries} tries: {last}")

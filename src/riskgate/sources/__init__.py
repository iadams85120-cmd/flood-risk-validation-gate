"""Public data loaders. Each one downloads (or reads a local copy), logs provenance, and upserts into raw.*"""
from __future__ import annotations

import time
import urllib.request
from pathlib import Path

CACHE = Path("data/cache")
UA = {"User-Agent": "flood-risk-validation-gate (public-data research)"}


def fetch(url: str, retries: int = 3, timeout: int = 120) -> bytes:
    last = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except Exception as exc:  # transient network errors: back off and retry
            last = exc
            time.sleep(2 ** attempt)
    raise RuntimeError(f"failed to fetch {url}: {last}")


def cached(url: str, name: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / name
    if not path.exists():
        path.write_bytes(fetch(url))
    return path

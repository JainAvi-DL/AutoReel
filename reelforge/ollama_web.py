"""Optional Ollama Web Search API connector.

This is separate from the local Ollama model runtime. It uses Ollama's cloud web
search/fetch endpoints and requires OLLAMA_API_KEY from https://ollama.com/settings/keys.
"""
from __future__ import annotations

import requests

from . import config

API_BASE = "https://ollama.com/api"
TIMEOUT = 30


def available() -> bool:
    return bool(config.env("OLLAMA_API_KEY"))


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.env('OLLAMA_API_KEY')}"}


def search(query: str, max_results: int = 5) -> list[dict]:
    """Return web results: [{title, url, content}, ...]."""
    if not available():
        return []
    resp = requests.post(
        f"{API_BASE}/web_search",
        headers=_headers(),
        json={"query": query, "max_results": max(1, min(max_results, 10))},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    return [r for r in data.get("results", []) if r.get("url")]


def fetch(url: str) -> dict:
    """Fetch one page through Ollama's Web Fetch API."""
    if not available():
        return {}
    resp = requests.post(
        f"{API_BASE}/web_fetch",
        headers=_headers(),
        json={"url": url},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()
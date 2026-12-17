"""Shared test setup.

* No test may reach the internet through the free-media helpers (photo search, page screenshot).
* The style-pack "variety" score must not depend on the real database of past reels.
"""
import pytest

from reelforge import media, styles
from reelforge.stages import director


@pytest.fixture(autouse=True)
def _offline_media(monkeypatch):
    monkeypatch.setattr(media, "search_openverse", lambda *a, **k: [])
    monkeypatch.setattr(media, "search_nasa", lambda *a, **k: [])
    monkeypatch.setattr(media, "search_commons", lambda *a, **k: [])
    monkeypatch.setattr(media, "screenshot_page", lambda *a, **k: None)
    monkeypatch.setattr(styles, "_recent_packs", lambda limit=5: [])
    # The director is an AI call: tests that want one replace director._ask themselves.
    monkeypatch.setattr(director, "_ask", lambda system, prompt, schema, fallback, provider=None: (fallback(), "offline"))

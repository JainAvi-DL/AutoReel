import json

from reelforge import ollama_web, research
from reelforge.stages import trends


class FakeResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def test_ollama_web_search_uses_rest_api(monkeypatch):
    captured = {}

    def fake_post(url, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResponse({"results": [{"title": "AI news", "url": "https://example.com", "content": "..."}]})

    monkeypatch.setattr(ollama_web.requests, "post", fake_post)
    monkeypatch.setattr(ollama_web.config, "env", lambda name: "secret" if name == "OLLAMA_API_KEY" else None)

    results = ollama_web.search("AI trends", max_results=3)

    assert captured["url"] == "https://ollama.com/api/web_search"
    assert captured["headers"]["Authorization"] == "Bearer secret"
    assert captured["json"] == {"query": "AI trends", "max_results": 3}
    assert results[0]["title"] == "AI news"


def test_ollama_web_trend_source_uses_channel_niche(monkeypatch):
    monkeypatch.setattr(
        trends.config,
        "load",
        lambda: {"trends": {"ollama_web": True}, "channel": {"niche": "AI and science"}},
    )
    monkeypatch.setattr("reelforge.ollama_web.available", lambda: True)
    monkeypatch.setattr(
        "reelforge.ollama_web.search",
        lambda query, max_results: [
            {"title": "New AI research", "url": "https://example.com/ai", "content": "..."}
        ],
    )

    results = trends._ollama_web()

    assert results == [{
        "source": "ollama_web",
        "title": "New AI research",
        "score": 90,
        "url": "https://example.com/ai",
        "extra": "...",
    }]


def test_research_ollama_extracts_facts_and_merges_sources(monkeypatch):
    monkeypatch.setattr(
        research.ollama_web,
        "search",
        lambda query, max_results: [{
            "title": "GPS relativity",
            "url": "https://example.com/gps",
            "content": "GPS satellites use precise timing signals because relativity affects their clocks.",
        }],
    )
    monkeypatch.setattr(research.ollama_web, "fetch", lambda url: {})

    web = research._research_ollama({"topic": "GPS relativity"}, max_sources=2)
    browser = {
        "sources": [{"title": "GPS basics", "url": "https://example.com/basics"}],
        "facts": [{
            "text": "GPS receivers calculate position from satellite timing signals.",
            "source": "https://example.com/basics",
            "source_title": "GPS basics",
        }],
    }
    merged = research._merge_research(web, browser, max_sources=2)

    assert len(web["sources"]) == 1
    assert "relativity affects their clocks" in web["facts"][0]["text"]
    assert len(merged["sources"]) == 2
    assert len(merged["facts"]) == 2
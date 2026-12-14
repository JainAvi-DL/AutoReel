from types import SimpleNamespace

from reelforge import research
from reelforge.stages import script


def test_select_facts_keeps_explanations_and_filters_navigation():
    text = (
        "We use cookies to improve your experience. "
        "GPS satellites broadcast timing signals that receivers use to calculate position. "
        "The system works because precise clocks reveal tiny differences in signal travel time. "
        "Subscribe to our newsletter for more updates."
    )

    facts = research._select_facts(text, "How GPS uses relativity", limit=3)

    assert any("GPS satellites" in fact for fact in facts)
    assert all("cookie" not in fact.lower() for fact in facts)
    assert all("subscribe" not in fact.lower() for fact in facts)


def test_safe_url_allows_articles_but_blocks_social_and_trend_pages():
    assert research._safe_url("https://en.wikipedia.org/wiki/GPS")
    assert research._safe_url("https://www.reddit.com/r/technology") is None
    assert research._safe_url("https://trends.google.com/trends/explore?q=gps") is None
    assert research._safe_url("javascript:alert(1)") is None


def test_offline_script_uses_research_facts(monkeypatch):
    facts = [
        {
            "text": "GPS satellites broadcast timing signals that receivers use to calculate position.",
            "source": "https://en.wikipedia.org/wiki/GPS",
            "source_title": "GPS",
        },
        {
            "text": "The system works because precise clocks reveal tiny differences in signal travel time.",
            "source": "https://en.wikipedia.org/wiki/GPS",
            "source_title": "GPS",
        },
    ]
    topic = {
        "topic": "How GPS uses relativity",
        "angle": "The physics behind everyday navigation",
        "research": {"sources": [{"title": "GPS", "url": facts[0]["source"]}], "facts": facts},
    }
    ctx = SimpleNamespace(cfg={
        "script": {"target_seconds": 35},
        "channel": {
            "niche": "science",
            "audience": "curious adults",
            "tone": "clear",
            "language": "English",
        },
    })
    monkeypatch.setattr(script.llm, "_provider", lambda: "none")

    data, source = script.write(ctx, topic)

    assert source == "offline"
    assert data["hook"] == "Here is the key idea, in plain English."
    assert data["scenes"][0]["narration"] == facts[0]["text"]
    assert "Nobody talks about this" not in data["hook"]
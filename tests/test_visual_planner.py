from pathlib import Path

from reelforge import visuals


COLORS = [(124, 58, 237), (236, 72, 153), (14, 165, 233)]
ACCENT = (255, 214, 10)


def test_extract_comparisons_requires_shared_units():
    points = visuals.extract_comparisons("Phone A lasts 12 hours. Phone B lasts 9 hours.")

    assert points == [
        {"label": "Phone A", "value": "12", "unit": "hours"},
        {"label": "Phone B", "value": "9", "unit": "hours"},
    ]
    assert visuals.extract_comparisons("One value is 12 hours and another is 5 GB.") == []


def test_planner_selects_chart_for_comparable_numbers(tmp_path):
    topic = {
        "topic": "Phone battery life",
        "research": {"facts": [{
            "text": "Phone A lasts 12 hours. Phone B lasts 9 hours.",
            "source": "https://example.com/battery",
            "source_title": "Battery test",
        }]},
    }
    script = {"scenes": [{
        "narration": "Phone A lasts longer than Phone B.",
        "on_screen_text": "Battery comparison",
        "visual_keyword": "phone",
        "emoji": "",
    }]}

    plan = visuals.plan_visuals(topic, script, {"visuals": {}}, [False, False, False])

    assert plan[1]["kind"] == "bar_chart"
    assert plan[1]["renderer"] == "native"
    assert plan[1]["score"] > 80
    assert "score" in plan[1]["reason"]


def test_supervisor_rejects_values_not_in_source():
    entry = {
        "kind": "bar_chart",
        "fact": "Phone A lasts 12 hours. Phone B lasts 9 hours.",
        "source": "https://example.com",
        "data": {"points": [
            {"label": "Phone A", "value": "12", "unit": "hours"},
            {"label": "Phone B", "value": "99", "unit": "hours"},
        ]},
    }

    errors = visuals._validate_entry(entry)

    assert any("not present" in error for error in errors)


def test_planner_uses_terminal_for_commands():
    topic = {
        "topic": "Run a local server",
        "research": {"facts": [{
            "text": "Run python -m http.server 8789 in the movie folder.",
            "source": "https://example.com/server",
            "source_title": "Server guide",
        }]},
    }
    script = {"scenes": [{
        "narration": "Run one local server command.",
        "on_screen_text": "One command",
        "visual_keyword": "terminal",
        "emoji": "",
    }]}

    plan = visuals.plan_visuals(topic, script, {"visuals": {}}, [False, False, False])

    assert plan[1]["kind"] == "terminal"


def test_planner_uses_timeline_for_years():
    topic = {
        "topic": "Project history",
        "research": {"facts": [{
            "text": "In 1990 the project began. In 2005 it launched worldwide.",
            "source": "https://example.com/history",
            "source_title": "History",
        }]},
    }
    script = {"scenes": [{
        "narration": "The project took years to launch.",
        "on_screen_text": "History",
        "visual_keyword": "timeline",
        "emoji": "",
    }]}

    plan = visuals.plan_visuals(topic, script, {"visuals": {}}, [False, False, False])

    assert plan[1]["kind"] == "timeline"


def test_render_visuals_produces_images(tmp_path):
    topic = {
        "topic": "Phone battery life",
        "research": {"facts": [{
            "text": "Phone A lasts 12 hours. Phone B lasts 9 hours.",
            "source": "https://example.com/battery",
            "source_title": "Battery test",
        }]},
    }
    script = {"scenes": [{
        "narration": "Phone A lasts longer.",
        "on_screen_text": "Battery comparison",
        "visual_keyword": "phone",
        "emoji": "",
    }]}
    cfg = {"visuals": {}}
    plan = visuals.plan_visuals(topic, script, cfg, [False, False, False])

    rendered = visuals.render_visuals(plan, 720, 1280, COLORS, ACCENT, tmp_path, lambda *a, **k: None)

    assert rendered[1] is not None
    assert rendered[1]["image"].size == (720, 1280)
    assert rendered[1]["image"].getbbox() is not None


def test_local_assets_require_licence_and_source(tmp_path, monkeypatch):
    folder = tmp_path / "visuals"
    folder.mkdir()
    (folder / "chip.png").write_bytes(b"fake")
    (folder / "manifest.json").write_text(
        '{"assets": [{"file": "chip.png", "tags": ["chip"], "license": "CC0"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(visuals.config, "ASSETS", tmp_path)

    assert visuals.load_assets({"visuals": {"local_assets": True}}) == []


def test_licensed_local_asset_is_planned_and_rendered(tmp_path, monkeypatch):
    from PIL import Image

    folder = tmp_path / "visuals"
    folder.mkdir()
    Image.new("RGB", (320, 480), (30, 90, 160)).save(folder / "gps.png")
    (folder / "manifest.json").write_text(
        '{"assets": [{"file": "gps.png", "tags": ["gps", "receiver"], '
        '"source": "https://example.com/gps-image", "license": "CC0", "author": "Test"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(visuals.config, "ASSETS", tmp_path)
    topic = {
        "topic": "GPS receiver",
        "research": {"facts": [{
            "text": "A GPS receiver.",
            "source": "https://example.com/gps",
            "source_title": "GPS",
        }]},
    }
    script = {"scenes": [{
        "narration": "A GPS receiver.",
        "on_screen_text": "Receiver",
        "visual_keyword": "gps",
        "emoji": "",
    }]}

    plan = visuals.plan_visuals(topic, script, {"visuals": {"local_assets": True}},
                                [False, False, False])
    rendered = visuals.render_visuals(plan, 720, 1280, COLORS, ACCENT, tmp_path,
                                      lambda *a, **k: None)

    assert plan[1]["kind"] == "local_asset"
    assert rendered[1]["image"].getbbox() is not None
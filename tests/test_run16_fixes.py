"""Fixes from the run 16 review: unfinished ending, wrong number card, wrong research page, photos."""
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from reelforge import decisions, factcheck, media, orchestrator, visuals
from reelforge.stages import script, trends, video

DEFEAT_DEVICE = ('Volkswagen\'s "defeat device" is specially-written engine-management-unit firmware that '
                 'detects "the position of the steering wheel, vehicle speed, the duration of the engine\'s '
                 'operation, and barometric pressure" when positioned on a dynamometer using the FTP-75 test schedule.')


def _wav(path: Path, seconds: float, loud_until: float) -> Path:
    sr = 48000
    t = np.arange(int(sr * seconds)) / sr
    mono = np.where(t < loud_until, 0.3 * np.sin(2 * np.pi * 220 * t), 0.0)
    pcm = (mono * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())
    return path


# ---------------------------------------------------------------- the ending

@pytest.mark.parametrize("line,open_", [
    ("Kyuki sach toh ye hai ki", True), ("And the reason is that", True), ("Aur phir...", True),
    ("Yahi hai asli sach.", False), ("Ab aap jaante hain kyun", False), ("", False)])
def test_unfinished_lines_are_detected(line, open_):
    assert script.is_open_ended(line) is open_


def test_an_unfinished_loop_line_is_dropped_unless_seamless_loops_are_on():
    s = {"loop_line": "Kyuki sach toh ye hai ki", "scenes": [], "cta_on_screen": "RETURN YOUR TV?"}
    assert script.normalise(dict(s))["loop_line"] == ""
    assert script.normalise(dict(s), seamless_loop=True)["loop_line"] == "Kyuki sach toh ye hai ki"
    done = {**s, "loop_line": "Ab aap jaante hain kyun"}
    assert script.normalise(done)["loop_line"] == "Ab aap jaante hain kyun"


def test_last_sound_finds_where_the_voice_goes_quiet(tmp_path):
    assert abs(video.last_sound(_wav(tmp_path / "v.wav", 3.0, 1.8)) - 1.8) <= 0.06
    assert video.last_sound(_wav(tmp_path / "s.wav", 1.0, 0.0)) == 0.0


def _ctx(tmp_path, logs, **cfg):
    class Ctx:
        def __init__(self):
            self.cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "pillow",
                                  "use_stock_video": False, "crf": 30, "transition_seconds": 0},
                        "media": {"sfx": False, "free_photos": False, "source_page": False}, **cfg}
            self.workdir = tmp_path

        def step(self, *a, **k): pass
        def log(self, msg, *a, **k): logs.append(msg)
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass
    return Ctx()


SCRIPT = {"hook": "A hook.", "hook_on_screen": "HOOK", "hook_style": "question",
          "loop_line": "Kyuki sach toh ye hai ki",
          "scenes": [{"narration": "One useful fact.", "on_screen_text": "Fact", "visual_keyword": "x", "emoji": ""}],
          "cta": "Follow.", "cta_on_screen": "FOLLOW"}


def test_render_drops_an_old_unfinished_loop_line(tmp_path, monkeypatch):
    spoken = []
    wav = _wav(tmp_path / "voice.wav", 2.0, 1.5)
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (spoken.append(text), (wav, 2.0, []))[1])
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    logs = []
    result = video.render(_ctx(tmp_path, logs), {"topic": "Science", "research": {"facts": []}}, dict(SCRIPT), "t")
    assert "ye hai ki" not in spoken[0] and spoken[0].endswith("Follow.")
    assert all(s["kind"] != "loop" for s in result["plan"]["scenes"])
    assert any("dropped the unfinished loop line" in m for m in logs)


def test_video_never_ends_before_the_voice_goes_quiet(tmp_path, monkeypatch):
    wav = _wav(tmp_path / "voice.wav", 3.0, 1.8)
    # Timings for every word, but they end at 0.9 s while the voice is audible until 1.8 s.
    marks = [{"text": w, "start": k * 0.15, "end": k * 0.15 + 0.15}
             for k, w in enumerate("A hook. One useful fact. Follow.".split())]
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 3.0, marks))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    logs = []
    result = video.render(_ctx(tmp_path, logs, video={"width": 270, "height": 480, "fps": 5, "voice": "t",
                                                       "engine": "pillow", "use_stock_video": False, "crf": 30,
                                                       "transition_seconds": 0, "max_pause_seconds": 0}),
                          {"topic": "Science", "research": {"facts": []}}, {**SCRIPT, "loop_line": ""}, "t")
    assert result["duration"] >= 1.8 + 0.5
    assert any("still audible" in m for m in logs)


# ---------------------------------------------------------------- numbers on screen

def test_numbers_inside_names_and_codes_are_not_amounts():
    assert factcheck.numbers(DEFEAT_DEVICE) == []
    assert [n["value"] for n in factcheck.numbers("The car drove 75 km on the test.")] == ["75"]


def test_a_number_card_must_show_a_number_the_scene_says():
    topic = {"topic": "TV firmware cheating", "research": {"facts": [
        {"text": DEFEAT_DEVICE + " It found 44 cars.", "source": "https://e/vw", "source_title": "VW"},
        {"text": "As of 1 June 2020, the scandal had cost VW $33.3 billion in fines.", "source": "https://e/vw",
         "source_title": "VW"}]}}
    scenes = {"scenes": [
        {"narration": "Ab wahi tech TVs mein hai. HDR tests ke waqt firmware brightness boost kar deta hai.",
         "on_screen_text": "TV FIRMWARE TRICKS", "visual_keyword": "tv", "emoji": ""},
        {"narration": "Is jhoot ki keemat? $33.3 billion ka total kharcha.",
         "on_screen_text": "COST OF LYING: $33.3B", "visual_keyword": "money", "emoji": ""}]}
    plan = visuals.plan_visuals(topic, scenes, {"visuals": {}}, [False] * 4)
    assert plan[1]["fact_match"] < visuals.STRONG_FACT_MATCH
    assert plan[1]["kind"] != "number_card"   # 44 is never said in the TV scene
    assert plan[2]["kind"] == "number_card" and plan[2]["data"]["value"] == "33.3"
    assert visuals.said_in_scene("3874", {"narration": "3,874 meters per second"})
    card = {"kind": "number_card", "data": {"value": "44"}}
    assert visuals.scene_errors(card, scenes["scenes"][0], 0.15)
    assert not visuals.scene_errors(card, scenes["scenes"][0], 0.6)  # a closely matching fact may add it


def test_the_map_follows_what_the_scene_says_not_the_fact():
    names = ["United States of America", "Germany", "India"]
    scene = {"narration": "2015 mein Volkswagen ne defeat device banaya.", "on_screen_text": "DIESELGATE"}
    fact = "The United States Environmental Protection Agency issued a notice of violation."
    cands = visuals._candidates({"topic": "Dieselgate"}, scene, fact, {"source": "s"}, False, [],
                                {"visuals": {}}, None, {}, {"countries": names})
    assert not any(c["kind"] == "map" for c in cands)


# ---------------------------------------------------------------- research reads the real story

RAW = [{"title": "Rtings discovers TV firmware mentioning their name, used to cheat during testing",
        "url": "https://www.rtings.com/tv/news/firmware", "score": 90, "source": "hackernews"},
       {"title": "OpenPilot 1.0", "url": "https://blog.comma.ai/openpilot1.0/", "score": 80, "source": "hackernews"}]


def test_a_rewritten_trend_title_still_finds_its_link():
    topic = {"topic": "The 'TV Firmware Cheating' Scandal", "source_trend": "Rtings TV firmware cheating"}
    assert trends.trend_link(topic, RAW)[0] == "https://www.rtings.com/tv/news/firmware"
    assert trends.trend_link({"topic": "OpenPilot", "source_trend": "OpenPilot 1.0"}, RAW)[0].endswith("openpilot1.0/")
    assert trends.trend_link({"topic": "Quantum batteries", "source_trend": "Quantum batteries"}, RAW) == ("", "")


def test_weakly_sourced_scenes_are_flagged_for_review():
    topic = {"topic": "TV cheating", "research": {"facts": [{"text": "x"}], "quality": {"level": "good"}}}
    vid = {"plan": {"visual_plan": [{"scene": 1, "kind": "map", "fact_match": 0.64},
                                    {"scene": 2, "kind": "number_card", "fact_match": 0.73},
                                    {"scene": 3, "kind": "headline", "fact_match": 0.15},
                                    {"scene": 4, "kind": "headline", "fact_match": 0.08}],
                    "scenes": [{}, {"title": "DIESELGATE"}, {"title": "COST"}, {"title": "TV TRICKS"},
                               {"title": "FAKE SCORES"}]}}
    flags = orchestrator.quality_flags(topic, vid, "gemini", {}, None, None)
    assert any(f.startswith("Weakly sourced: 2 of 4") and "TV TRICKS" in f for f in flags)


# ---------------------------------------------------------------- free photos

def _item(title, url, w=2000, h=3000):
    return {"provider": "openverse", "url": url, "title": title, "tags": [], "width": w, "height": h,
            "licence": "CC0", "page": "p", "creator": ""}


def test_a_photo_about_the_subject_beats_a_caption_that_mentions_it():
    q = "television screen bright"
    cafe = _item("The interior of a cafe with a sign that says CLEANSE YOUR SOUL and a small television "
                 "screen above it. Plants are placed on the floor below the sign.", "u1", 1536, 2048)
    tv = _item("Television screen Netflix logo, location", "u2", 2000, 1500)
    assert media.photo_points(tv, q)[0] > media.photo_points(cafe, q)[0]


def test_commons_photos_download_through_the_thumbnail_api_and_fall_back(tmp_path, monkeypatch):
    calls = []

    class Resp:
        def __init__(self, status, payload=None, ctype="image/jpeg"):
            self.status, self.payload, self.headers, self.content = status, payload, {"content-type": ctype}, b"img"

        def raise_for_status(self):
            if self.status >= 400:
                import requests
                raise requests.HTTPError(str(self.status))

        def json(self):
            return self.payload

    def fake_get(url, params=None, **k):
        calls.append(url)
        if "api.php" in url:
            name = params["titles"][5:]
            return Resp(200, {"query": {"pages": {"1": {"imageinfo": [{"thumburl": f"https://thumb/{name}"}]}}}})
        if url == "https://thumb/Engine_one.jpg":
            return Resp(429)  # the best photo fails ...
        return Resp(200)       # ... so the next one is used

    items = [_item("Volkswagen engine one", "https://upload.wikimedia.org/wikipedia/commons/4/41/Engine_one.jpg"),
             _item("Volkswagen engine two", "https://upload.wikimedia.org/wikipedia/commons/1/12/Engine_two.jpg",
                   1500, 2000)]
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: items)
    monkeypatch.setattr(media, "_polite", lambda *a: None)
    monkeypatch.setattr("requests.get", fake_get)
    logs = []
    ctx = SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m))
    path = media.find_photo(ctx, "volkswagen engine", "scene 1", tmp_path)
    assert path is not None and json.loads(path.with_suffix(".json").read_text())["downloaded_from"] == "https://thumb/Engine_two.jpg"
    assert not any("upload.wikimedia.org" in c and "api.php" not in c for c in calls)  # originals never requested
    assert any("could not be downloaded" in m for m in logs)

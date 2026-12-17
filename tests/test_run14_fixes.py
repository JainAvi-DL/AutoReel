"""Fixes from run 14: sleep during render, Gemini 503 without failover, output bugs."""
from types import SimpleNamespace

from reelforge import factcheck, llm, power, visuals
from reelforge.stages import metadata

SCHEMA = {"type": "object", "properties": {}, "required": []}


class Busy(Exception):
    code = 503

    def __str__(self):
        return "503 UNAVAILABLE. This model is currently experiencing high demand."


def _providers(monkeypatch, gemini, ollama=lambda *a: {"from": "ollama"}):
    monkeypatch.setattr(llm, "_provider", lambda: "gemini")
    monkeypatch.setattr(llm, "_get_client", lambda provider: {"models": ["qwen3.5:4b"]})
    monkeypatch.setattr(llm, "available", lambda provider=None: provider in ("gemini", "ollama"))
    monkeypatch.setattr(llm, "_model", lambda provider: f"{provider}-model")
    monkeypatch.setattr(llm, "_gemini_json", gemini)
    monkeypatch.setattr(llm, "_ollama_json", ollama)
    sleeps = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))
    llm._unusable_models.clear()
    return sleeps


def test_busy_gemini_is_retried_once_then_succeeds(monkeypatch):
    calls = []

    def gemini(*a):
        calls.append(1)
        if len(calls) == 1:
            raise Busy()
        return {"from": "gemini"}

    sleeps = _providers(monkeypatch, gemini)
    assert llm.ask_json("s", "p", SCHEMA, fallback=lambda: {"offline": True}) == ({"from": "gemini"}, "gemini")
    assert len(calls) == 2 and sleeps == [llm.RETRY_DELAY_SECONDS]


def test_gemini_outage_fails_over_to_ollama_instead_of_offline(monkeypatch):
    def gemini(*a):
        raise Busy()

    _providers(monkeypatch, gemini)
    assert llm.ask_json("s", "p", SCHEMA, fallback=lambda: {"offline": True}) == ({"from": "ollama"}, "ollama")


def test_network_down_fails_over_without_waiting(monkeypatch):
    def gemini(*a):
        raise OSError("[WinError 10065] A socket operation was attempted to an unreachable host")

    sleeps = _providers(monkeypatch, gemini)
    assert llm.ask_json("s", "p", SCHEMA, fallback=lambda: {"offline": True})[1] == "ollama"
    assert sleeps == []  # only "busy" errors are worth a retry


def test_contest_drafts_never_fail_over(monkeypatch):
    def gemini(*a):
        raise Busy()

    _providers(monkeypatch, gemini)
    data, source = llm.ask_json("s", "p", SCHEMA, fallback=lambda: {"offline": True},
                                provider="gemini", failover=False)
    assert source == "offline" and data == {"offline": True}


def test_failover_can_be_turned_off_in_config(monkeypatch):
    def gemini(*a):
        raise Busy()

    _providers(monkeypatch, gemini)
    monkeypatch.setattr(llm.config, "load", lambda: {"llm": {"failover": False}})
    assert llm.ask_json("s", "p", SCHEMA, fallback=lambda: {"offline": True})[1] == "offline"


# ---------------------------------------------------------------- keep awake

def test_keep_awake_sets_and_clears_the_windows_request(monkeypatch):
    states = []
    monkeypatch.setattr(power.sys, "platform", "win32")
    monkeypatch.setattr(power, "_set_state", lambda flags: states.append(flags) or True)
    with power.keep_awake(True) as awake:
        assert awake is True
    assert states[0] == power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED | power.ES_DISPLAY_REQUIRED
    assert states[-1] == power.ES_CONTINUOUS


def test_keep_awake_disabled_or_failing_never_breaks_a_run(monkeypatch):
    monkeypatch.setattr(power.sys, "platform", "win32")
    monkeypatch.setattr(power, "_set_state", lambda flags: (_ for _ in ()).throw(OSError("no")))
    with power.keep_awake(True) as awake:
        assert awake is False
    with power.keep_awake(False) as awake:
        assert awake is False


# ---------------------------------------------------------------- output bugs

def test_speed_units_are_not_split():
    n = factcheck.best_number("The GPS satellites move at 3874 m/s relative to Earth's center.")
    assert n["value"] == "3874" and n["unit"] == "m/s"
    assert n["label"] == "GPS satellites move"
    assert factcheck.best_number("The train runs at 320 km/h on the new line.")["unit"] == "km/h"
    # the existing cases keep their labels
    assert factcheck.best_number("Each spike is the letter read from 130 ms of vibration.")["label"] == "vibration"
    assert factcheck.best_number("Phone A lasts 12 hours.")["label"] == "Phone A lasts"


def test_hinglish_function_words_are_not_key_ideas():
    words = factcheck.terms("Kyuki satellite gravity well se door hain, agar scientists hisaab na lagaye")
    assert "kyuki" not in words and "agar" not in words and "hisaab" not in words
    assert "satellite" in words and "gravity" in words and "scientists" in words
    topic = {"topic": "GPS relativity", "research": {"facts": []}}
    scenes = {"scenes": [{"narration": "Kyuki satellite gravity well se door hain, inke clocks fast chalte hain.",
                          "on_screen_text": "Clocks tick faster", "visual_keyword": "x", "emoji": ""}]}
    plan = visuals.plan_visuals(topic, scenes, {"visuals": {}}, [False] * 3)
    # Phase 3: the planner may now pick a kinetic headline instead of the concept diagram,
    # so check the key words of both the chosen visual and the concept option.
    data = plan[1]["data"]
    assert "kyuki" not in (data.get("keywords") or []) and data.get("keyword") != "kyuki"
    scene = scenes["scenes"][0]
    concept = next(c for c in visuals._candidates(topic, scene, scene["narration"], None, False, [],
                                                  {"visuals": {}}, None) if c["kind"] == "concept")
    assert "kyuki" not in concept["data"]["keywords"]


def test_offline_hashtags_name_the_subject():
    steps = []
    ctx = SimpleNamespace(cfg={"channel": {"niche": "science", "audience": "adults"}},
                          step=lambda *a, **k: steps.append(a), log=lambda *a, **k: None)
    topic = {"topic": "How GPS uses Einstein's relativity every day"}
    sc = {"hook": "Aapka GPS Einstein ki vajah se kaam karta hai.", "cta": "Share karein.",
          "scenes": [{"narration": "GPS satellites 3,874 meters per second se ghoomte hain."}]}
    original = llm.ask_json
    llm.ask_json = lambda **kw: (kw["fallback"](), "offline")
    try:
        meta = metadata.run(ctx, topic, sc, {})
    finally:
        llm.ask_json = original
    tags = meta["hashtags"]
    assert "#gps" in tags and "#einstein" in tags and "#relativity" in tags
    assert not {"#uses", "#every", "#learnontiktok"} & set(tags)

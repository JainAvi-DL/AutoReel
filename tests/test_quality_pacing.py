"""Step 1 of the non-generic video plan: data quality and pacing."""
import math
import wave
from pathlib import Path

import numpy as np

from reelforge import factcheck, orchestrator, research, visuals
from reelforge.stages import script, video

COLORS = [(124, 58, 237), (236, 72, 153), (14, 165, 233)]
ACCENT = (255, 214, 10)


# ---------------------------------------------------------------- number sanity

def test_numbers_skip_footnotes_years_and_versions():
    assert factcheck.best_number('A collaboration."[27] For Rushkoff, open source offered a promise.') is None
    assert factcheck.best_number("A book published in 2011 focused on digital communication.") is None
    assert factcheck.best_number("You need Python 3.11+ and the Xcode command line tools.") is None
    assert factcheck.best_number("I tested on a MacBook Air M5 with macOS 26.6.2.") is None
    assert factcheck.best_number("Copyright © 1996 Example Corp.") is None


def test_numbers_keep_labelled_counts_and_units():
    count = factcheck.best_number("One MacBook Air, 17,458 labelled keystrokes over 12 short sessions.")
    assert count["value"] == "17,458" and count["label"] == "labelled keystrokes"
    rate = factcheck.best_number("Groq serves 500 tokens per second on its LPU.")
    assert rate["value"] == "500" and rate["unit"] == "tokens" and rate["label"].startswith("per second")
    assert factcheck.best_number("The model is 3x faster than before.")["unit"] == "x"
    years = factcheck.numbers("In 1990 the project began.", include_years=True)
    assert years and years[0]["is_year"]


# ---------------------------------------------------------------- research relevance

def _topic():
    return {"topic": "Why Open Source Payments are Breaking",
            "angle": "GitHub Sponsors is struggling and legacy payment systems ignore maintainers.",
            "source_trend": "GitHub Sponsors (HackerNews)", "url": ""}


def test_page_gate_rejects_pages_that_share_one_filler_phrase():
    profile = factcheck.topic_profile(_topic())
    rejected = []
    judaism = ("Rushkoff used the term open source for Judaism to describe a democratic model "
               "for collaborating on a shared religious source code. " * 5)
    assert research._gate_page(profile, "Open Source Judaism", "https://w/x", judaism,
                               False, 0.45, rejected) is None
    assert "only shares" in rejected[0]["reason"]
    github = ("GitHub Sponsors lets developers receive payments for open source work. "
              "GitHub covers payment processing costs for sponsored maintainers. " * 4)
    assert research._gate_page(profile, "GitHub", "https://w/gh", github, False, 0.45, []) is not None


def test_select_facts_drops_off_topic_and_fragment_sentences():
    text = ("you've got to learn the code in order to alter it, he said about GitHub Sponsors payments. "
            "GitHub Sponsors lets maintainers receive payments from companies that use their code. "
            "The Fourth Industrial Revolution describes rapid change in technology and industry. "
            "Payment processors flag many small international GitHub Sponsors transfers as risky.[12]")
    facts = research._select_facts(text, _topic(), limit=5)
    assert any(f.startswith("GitHub Sponsors lets") for f in facts)
    assert all("Fourth Industrial" not in f for f in facts)
    assert all(not f[0].islower() for f in facts)
    assert all("[12]" not in f for f in facts)


def test_research_quality_levels():
    assert research.research_quality({"sources": [], "facts": []})["level"] == "none"
    thin = {"sources": [{"url": "u", "relevance": 0.9}], "facts": [{"text": "a"}, {"text": "b"}]}
    assert research.research_quality(thin)["level"] == "low"
    good = {"sources": [{"url": "u", "relevance": 0.9}],
            "facts": [{"text": "fact one"}, {"text": "fact two"}, {"text": "fact three"}]}
    assert research.research_quality(good)["level"] == "good"


# ---------------------------------------------------------------- fact-to-scene matching

def test_planner_matches_facts_by_meaning_not_position():
    topic = {"topic": "Phones and GPS", "research": {"facts": [
        {"text": "Phone A lasts 12 hours. Phone B lasts 9 hours.", "source": "https://e/battery",
         "source_title": "Battery test"},
        {"text": "GPS satellites broadcast timing signals that receivers use to calculate position.",
         "source": "https://e/gps", "source_title": "GPS"},
    ]}}
    scenes = {"scenes": [
        {"narration": "Your phone finds you because GPS satellites send timing signals.",
         "on_screen_text": "Timing signals", "visual_keyword": "gps", "emoji": ""},
        {"narration": "And battery life? Phone A lasts 12 hours while Phone B lasts 9.",
         "on_screen_text": "Battery life", "visual_keyword": "phone", "emoji": ""},
    ]}
    plan = visuals.plan_visuals(topic, scenes, {"visuals": {}}, [False] * 4)
    assert plan[1]["source"] == "https://e/gps"
    assert plan[2]["source"] == "https://e/battery"
    assert plan[2]["kind"] in ("bar_chart", "table")
    assert plan[1]["fact_matched"] and plan[1]["fact_match"] >= visuals.MIN_FACT_MATCH


def test_unmatched_scene_uses_no_research_number():
    topic = {"topic": "Phones", "research": {"facts": [
        {"text": "The company was founded in 1996 and has 40,000 employees.", "source": "https://e/c",
         "source_title": "Company"}]}}
    scenes = {"scenes": [{"narration": "Quantum tunnelling lets electrons cross barriers.",
                          "on_screen_text": "Tunnelling", "visual_keyword": "quantum", "emoji": ""}]}
    plan = visuals.plan_visuals(topic, scenes, {"visuals": {}}, [False] * 3)
    assert not plan[1]["fact_matched"]
    assert plan[1]["kind"] != "number_card"
    assert plan[1]["data"]["topic"] == "Tunnelling"  # concept is built from the scene, not the topic


def test_supervisor_rejects_year_number_card():
    entry = {"kind": "number_card", "fact": "It launched in 2011 worldwide.", "source": "https://e",
             "data": {"value": "2011", "unit": "", "label": "launched"}}
    assert any("year" in e for e in visuals._validate_entry(entry))


def test_brief_is_a_hint_and_alternate_visual_is_rendered(tmp_path):
    topic = {"topic": "Phone battery", "research": {"facts": [
        {"text": "Phone A lasts 12 hours. Phone B lasts 9 hours.", "source": "https://e/b",
         "source_title": "Battery test"}]}}
    scenes = {"scenes": [{"narration": "Phone A lasts 12 hours and Phone B lasts 9 hours.",
                          "on_screen_text": "Battery", "visual_keyword": "phone", "emoji": "",
                          "visual": "timeline", "visual_note": "a timeline"}]}
    plan = visuals.plan_visuals(topic, scenes, {"visuals": {}}, [False] * 3)
    assert plan[1]["kind"] != "timeline"  # no dated events, so the brief cannot be honoured
    assert plan[1]["brief"]["honoured"] is False and "brief" in plan[1]["reason"]
    assert plan[1]["alternates"] and plan[1]["alternates"][0]["kind"] != plan[1]["kind"]
    rendered = visuals.render_visuals(plan, 720, 1280, COLORS, ACCENT, tmp_path, lambda *a, **k: None)
    assert len(rendered[1]["alts"]) == 1


# ---------------------------------------------------------------- script normalisation

def test_normalise_loop_line_and_cta():
    s = {"loop_line": "because", "cta_on_screen": "Follow for more!", "scenes": [{"visual": "chart"}]}
    out = script.normalise(s)
    assert out["loop_line"] == ""
    assert out["cta_on_screen"] == "SAVE THIS FOR LATER"
    assert out["scenes"][0]["visual"] == "auto"
    keep = script.normalise({"loop_line": "and that is why the hook", "cta_on_screen": "Comment SPEED",
                             "scenes": []})
    assert keep["loop_line"] == "and that is why the hook" and keep["cta_on_screen"] == "Comment SPEED"
    twice = {"narration": "Har key dabane par vibration hoti hai.", "visual": "process"}
    deduped = script.normalise({"scenes": [twice, dict(twice), {"narration": "Alag scene."}]})
    assert [x["narration"] for x in deduped["scenes"]] == [twice["narration"], "Alag scene."]


# ---------------------------------------------------------------- pacing

def _write_wav(path: Path, pieces: list[tuple[float, bool]], sr: int = 48000) -> None:
    chunks = []
    for seconds, tone in pieces:
        n = int(seconds * sr)
        t = np.arange(n) / sr
        mono = (0.3 * np.sin(2 * math.pi * 220 * t) if tone else np.zeros(n)) * 32767
        chunks.append(np.repeat(mono.astype(np.int16)[:, None], 2, axis=1))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.concatenate(chunks).tobytes())


def test_tighten_pauses_shortens_silence_and_shifts_timings(tmp_path):
    wav = tmp_path / "v.wav"
    _write_wav(wav, [(0.5, True), (1.0, False), (0.5, True)])
    marks = [{"text": "one", "start": 0.0, "end": 0.5}, {"text": "two", "start": 1.5, "end": 2.0}]
    duration, shifted, removed = video.tighten_pauses(wav, marks, 0.35)
    assert abs(removed - 0.65) < 0.02
    assert abs(duration - 1.35) < 0.02
    assert abs(shifted[1]["start"] - 0.85) < 0.02
    assert abs(video._wav_duration(wav) - duration) < 0.01


def test_tighten_pauses_never_cuts_sound(tmp_path):
    wav = tmp_path / "v.wav"
    _write_wav(wav, [(2.0, True)])  # timings claim a pause, but the audio is not silent
    marks = [{"text": "one", "start": 0.0, "end": 0.5}, {"text": "two", "start": 1.5, "end": 2.0}]
    duration, shifted, removed = video.tighten_pauses(wav, marks, 0.35)
    assert removed == 0 and shifted == marks and abs(duration - 2.0) < 0.01


def test_plan_beats_splits_long_scenes_on_word_starts():
    words = [f"w{i}," if i % 4 == 3 else f"w{i}" for i in range(20)]
    times = [(i * 0.45, i * 0.45 + 0.4) for i in range(20)]
    beats = video.plan_beats([(0.0, 9.0)], [(0, 20)], words, times, 4.0)[0]
    assert len(beats) >= 2
    assert all(b - a <= 4.6 for a, b in beats)
    starts = {round(t[0], 2) for t in times}
    assert all(round(a, 2) in starts for a, _ in beats[1:])
    assert video.plan_beats([(0.0, 3.0)], [(0, 5)], words, times, 4.0)[0] == [(0.0, 3.0)]


def test_render_ends_shortly_after_last_word(tmp_path, monkeypatch):
    wav_path = tmp_path / "voice.wav"
    _write_wav(wav_path, [(1.0, True), (1.5, False)])  # 1 s speech + 1.5 s trailing silence
    narration = "A short hook. One fact. Two facts. Follow now."
    words = narration.split()
    marks = [{"text": w.strip(".,"), "start": i * 0.12, "end": i * 0.12 + 0.1} for i, w in enumerate(words)]
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav_path, 2.5, marks))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *args: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *args: None)

    class Ctx:
        cfg = {"video": {
            "width": 720, "height": 1280, "fps": 10, "voice": "test", "theme": "auto",
            "caption_mode": "phrase", "use_stock_video": False, "generated_visuals": True,
            "robot_host": False, "transition_seconds": 0, "crf": 30, "max_beat_seconds": 4,
            "max_pause_seconds": 0.35, "end_padding_seconds": 0.7,
        }}
        workdir = tmp_path
        def step(self, *a, **k): pass
        def log(self, *a, **k): pass
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass

    sc = {"hook": "A short hook.", "hook_on_screen": "HOOK", "hook_style": "question",
          "scenes": [{"narration": "One fact.", "on_screen_text": "Fact", "visual_keyword": "x", "emoji": ""},
                     {"narration": "Two facts.", "on_screen_text": "Facts", "visual_keyword": "y", "emoji": ""}],
          "cta": "Follow now.", "cta_on_screen": "COMMENT FACT", "loop_line": ""}
    result = video.render(Ctx(), {"topic": "Science", "research": {"facts": []}}, sc, "Test")
    last_word_end = marks[-1]["end"]
    assert result["duration"] <= last_word_end + 0.7 + 0.05
    assert result["pacing"]["tail_seconds"] <= 0.75
    assert result["plan"]["scenes"][-1]["title"] == "COMMENT FACT"


# ---------------------------------------------------------------- approval flags

def test_quality_flags_warn_about_thin_research_and_generic_visuals():
    topic = {"research": {"quality": {"level": "low", "note": "only 1 relevant fact(s) from 1 source(s)"}}}
    vid = {"plan": {"visual_plan": [{"kind": "concept"}, {"kind": "concept"}, {"kind": "bar_chart"}]},
           "pacing": {"max_beat_seconds": 4, "longest_beat": 7.2}}
    flags = orchestrator.quality_flags(topic, vid, "offline", {"research": {"enabled": True}})
    text = " | ".join(flags)
    assert "Low research" in text and "Generic visuals" in text
    assert "Offline template" in text and "Slow pacing" in text
    good = {"research": {"quality": {"level": "good"}}}
    assert orchestrator.quality_flags(good, {"plan": {"visual_plan": [{"kind": "bar_chart"}]}},
                                      "gemini", {}) == []


# ---------------------------------------------------------------- unverified names

DEEPSEEK_FACT = "On 17 October, DeepSeek released an updated version of V4.1-Flash, named V4.1-Flash-1017."


def test_names_flag_a_version_the_model_remembered_instead():
    names = factcheck.ungrounded_names(["Is DeepSeek-V3 Flash actually the fastest AI model?"],
                                       [DEEPSEEK_FACT])
    assert names == ["DeepSeek-V3"]
    assert factcheck.ungrounded_names(["Is DeepSeek-v4.1-Flash the fastest AI model?"],
                                      [DEEPSEEK_FACT]) == []


def test_names_ignore_units_common_tokens_and_household_names():
    text = "It is 10x faster, 130ms per key, 4K video in 3D, on ChatGPT and YouTube, 17,000+ keys."
    assert factcheck.ungrounded_names([text], [DEEPSEEK_FACT]) == []


def test_names_check_product_versions_and_camel_case_names():
    evidence = ["GPT-6.3 Astra turns phones into film studios."]
    names = factcheck.ungrounded_names(
        ["GPT-6.3 Astra beats Gemini 3 thanks to FlashAttention."], evidence)
    assert names == ["Gemini 3", "FlashAttention"]


def test_names_work_inside_hindi_text():
    script_line = "मैंने टेस्ट किया मैकबुक एयर M5 पर। macOS 26.6.2 में यह काम करता है।"
    assert factcheck.ungrounded_names([script_line], ["I tested on a MacBook Air M5 with macOS 26.6.2."]) == []
    assert factcheck.ungrounded_names([script_line], ["A MacBook Air was used."]) == ["M5", "macOS 26.6.2"]


def test_quality_flags_warn_about_devanagari_on_screen():
    sc = {"hook": "क्या आपका मैक आपकी टाइपिंग सुन रहा है?", "scenes": []}
    assert any("Devanagari" in f for f in orchestrator.quality_flags({}, {}, "ollama", {}, sc))
    latin = {"hook": "AI ab sirf chat nahi karega.", "scenes": []}
    assert not any("Devanagari" in f for f in orchestrator.quality_flags({}, {}, "gemini", {}, latin))


def test_quality_flags_list_unverified_names_from_script_and_title():
    topic = {"source_trend": "Hackernews: DeepSeek-v4.1-Flash-1214",
             "research": {"quality": {"level": "good"},
                          "facts": [{"text": DEEPSEEK_FACT}], "sources": [{"title": "DeepSeek"}]}}
    sc = {"hook": "Is DeepSeek-V3 Flash the fastest?", "scenes": [{"narration": "It uses less memory."}]}
    flags = orchestrator.quality_flags(topic, {}, "gemini", {}, sc, {"title": "FlashAttention Explained"})
    assert any("Unverified names: DeepSeek-V3, FlashAttention" in f for f in flags)

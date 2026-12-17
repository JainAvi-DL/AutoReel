"""Review points 1-6 after run 16: loudness, motion variety, captions, new visuals, "TVs", research score."""
import inspect
import json
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from reelforge import decisions, htmlvideo, library, loudness, scoring, styles, visuals
from reelforge.stages import video


def _wav(path: Path, seconds: float, amp: float, sr: int = 48000) -> Path:
    t = np.arange(int(sr * seconds)) / sr
    rng = np.random.default_rng(3)
    # speech-like: a tone that comes and goes, plus a little noise
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 2.5 * t) ** 2
    mono = amp * env * (np.sin(2 * np.pi * 180 * t) + 0.3 * rng.standard_normal(len(t)))
    pcm = (np.clip(mono, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())
    return path


def _ctx():
    logs = []
    return SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m),
                           logs=logs)


# ---------------------------------------------------------------- 1 loudness

def test_a_quiet_voice_is_brought_to_minus_14_lufs_without_clipping(tmp_path):
    quiet = _wav(tmp_path / "q.wav", 6.0, 0.03)
    before = loudness.measure(quiet)["lufs"]
    res = loudness.normalize(quiet, tmp_path / "n.wav")
    after = loudness.measure(tmp_path / "n.wav")
    assert before < -25 and abs(after["lufs"] - (-14)) <= 1.0
    assert after["true_peak"] <= -1.0
    assert res["gain_db"] > 10
    with wave.open(str(tmp_path / "n.wav")) as w:
        assert w.getframerate() == 48000 and w.getnchannels() == 2


def test_silence_is_left_alone_and_zero_turns_loudness_off(tmp_path):
    silent = tmp_path / "s.wav"
    with wave.open(str(silent), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00" * 4 * 48000)
    assert loudness.normalize(silent, tmp_path / "o.wav")["mode"].startswith("skipped")
    ctx = SimpleNamespace(log=lambda *a, **k: None)
    assert video.finish_audio(ctx, silent, tmp_path, {"loudness_lufs": 0}) == (silent, None)


def test_music_never_halves_the_voice():
    assert "normalize=0" in inspect.getsource(htmlvideo._mux)  # the music is mixed when the parts are joined
    assert "normalize=0" in inspect.getsource(video.render)


# ---------------------------------------------------------------- 2 motion variety

@pytest.mark.parametrize("pack_id", list(styles.PACKS))
def test_no_move_returns_within_three_scenes(pack_id):
    p = styles.PACKS[pack_id]
    assert all(len(p[slot]) >= 3 for slot in ("enter", "transition", "emphasis"))
    plan = styles.plan_motion(_ctx(), pack_id, [{} for _ in range(10)], "The TV Firmware Cheating Scandal")
    for slot in ("enter", "transition", "emphasis"):
        seq = [m[slot] for m in plan if m[slot] != "cut"]
        for a, b, c in zip(seq, seq[1:], seq[2:]):
            assert len({a, b, c}) == 3, f"{pack_id} {slot}: {seq}"  # run 16 went slam/split/slam/split


def test_motion_decisions_show_why_a_move_was_blocked():
    ctx = _ctx()
    styles.plan_motion(ctx, "bold-kinetic", [{} for _ in range(3)], "x")
    last = ctx.decisions.records[-1]
    assert any(o["status"] == "rejected" and "last 2 scene" in o["why"] for o in last["options"])


# ---------------------------------------------------------------- 3 captions

RUN16 = ("Aapka expensive smart TV jaanta hai ki aap usey test kar rahe hain. 2015 mein Volkswagen ne "
         "'defeat device' software banaya. Ab wahi tech high-end TVs mein hai.").split()


def test_captions_follow_the_sentence():
    chunks = video.phrase_chunks(RUN16, 6)
    lines = [" ".join(RUN16[i] for i in c) for c in chunks]
    assert lines[:2] == ["Aapka expensive smart TV jaanta hai", "ki aap usey test kar rahe hain."]
    assert "Ab wahi tech high-end TVs mein hai." in lines   # not "... TVs mein" / "hai."
    assert [i for c in chunks for i in c] == list(range(len(RUN16)))  # every word once, in order
    assert all(len(c) <= 7 for c in chunks) and all(len(c) >= 2 for c in chunks)


def test_short_clauses_stay_whole_and_long_ones_split_evenly():
    words = "Is jhoot ki keemat? $33.3 billion ka total kharcha.".split()
    assert [len(c) for c in video.phrase_chunks(words, 6)] == [4, 5]
    long = "one two three four five six seven eight nine ten eleven twelve thirteen".split()
    sizes = [len(c) for c in video.phrase_chunks(long, 6)]
    assert sum(sizes) == 13 and max(sizes) - min(sizes) <= 2


# ---------------------------------------------------------------- 4 new visuals

S3 = "Ab wahi tech high-end TVs mein hai. HDR window tests ke waqt, TV ko pata chal jaata hai aur brightness boost kar deta hai."
S4 = "Lab mein result mast aata hai, lekin real life content mein brightness waisi nahi hoti. Ye artificial performance boosting hai."


def test_hinglish_cause_and_effect_becomes_steps():
    assert visuals.extract_chain(S3, strong_only=False) == [
        "HDR window tests ke waqt", "TV ko pata chal jaata hai", "brightness boost kar deta hai"]
    assert visuals.extract_chain(S3, strong_only=True) == []  # "aur" alone needs the writer's 'process' brief
    assert visuals.extract_chain("The chip heats up, so the phone slows down.") == [
        "The chip heats up", "the phone slows down"]


def test_a_contrast_becomes_a_versus_card():
    v = visuals.extract_versus(S4)
    assert v["left"] == {"title": "Lab", "text": "Lab mein result mast aata hai"}
    assert v["right"]["title"] == "real life content"
    assert visuals.extract_versus("In the lab the TV hits 2000 nits, but at home it shows 600.")["right"]["title"] == "home"
    assert visuals.extract_versus("No contrast in this sentence at all.") is None


def test_the_planner_uses_them_when_the_writer_asked():
    topic = {"topic": "TV cheating", "research": {"facts": []}}
    script = {"scenes": [
        {"narration": S3, "on_screen_text": "TV FIRMWARE TRICKS", "visual": "process", "visual_keyword": "tv", "emoji": ""},
        {"narration": S4, "on_screen_text": "FAKE BENCHMARK SCORES", "visual": "comparison", "visual_keyword": "tv", "emoji": ""}]}
    plan = visuals.plan_visuals(topic, script, {"visuals": {}}, [False] * 4)
    assert plan[1]["kind"] == "process" and plan[1]["brief"]["honoured"]
    assert plan[2]["kind"] == "versus" and plan[2]["brief"]["honoured"]
    assert not visuals._validate_entry(plan[2])


def test_pillow_draws_the_versus_card():
    entry = {"kind": "versus", "label": "v", "source_title": "", "fact": "",
             "data": visuals.extract_versus(S4)}
    img = visuals._render_kind(entry, 540, 960, [(124, 58, 237), (236, 72, 153), (14, 165, 233)], (255, 214, 10), 0.5)
    assert img.size == (540, 960) and img.getbbox() is not None


def _comp(pack_id, scenes):
    theme = ["#7c3aed", "#ec4899", "#0ea5e9"]
    comp = {"width": 270, "height": 480, "fps": 5, "duration": 4.0, "transition": 0.2,
            "theme": {"colors": theme, "accent": "#ffd60a"},
            "show": {"titles": True, "emoji": False, "progress": True, "robot": False},
            "captions": {"mode": "off"}, "scenes": scenes, "style": styles.style_spec(pack_id, theme, "#ffd60a")}
    if library.fonts_css_uri():
        comp["fonts_css"] = library.fonts_css_uri()
    return comp


@pytest.mark.parametrize("pack_id", ["bold-kinetic", "paper-tutorial"])
def test_the_browser_draws_versus_and_steps(pack_id, tmp_path):
    grad = {"type": "gradient", "colors": ["#111111", "#222222", "#333333"], "seed": 1}
    scenes = [
        {"kind": "scene", "start": 0, "end": 2.0, "title": "LAB vs LIFE", "emoji": "", "bg": grad, "beats": [[0, 2.0]],
         "motion": {"enter": "pop", "transition": "cut", "emphasis": "pulse"},
         "visual": {"kind": "versus", "label": "v", "source_title": "", "data": visuals.extract_versus(S4), "alts": []}},
        {"kind": "scene", "start": 2.0, "end": 4.0, "title": "TV TRICKS", "emoji": "", "bg": grad, "beats": [[2.0, 4.0]],
         "motion": {"enter": "rise", "transition": "zoom", "emphasis": "glow"},
         "visual": {"kind": "process", "label": "p", "source_title": "",
                    "data": {"steps": visuals.extract_chain(S3, strong_only=False)}, "alts": []}}]
    wav = tmp_path / "v.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00" * 4 * 48000 * 4)
    thumb = tmp_path / "t.jpg"
    htmlvideo.render(_comp(pack_id, scenes), wav=wav, out=tmp_path / "o.mp4", total=4.0, fps=5, thumb=thumb)
    assert thumb.exists() and Image.open(thumb).getbbox() is not None  # page errors would have raised


# ---------------------------------------------------------------- 5 "TVs" stays "TVs"

def test_plural_acronyms_and_brand_case_survive_uppercase():
    assert visuals.smart_upper("TVs are cheating on GPUs and iPhone tests") == "TVs ARE CHEATING ON GPUs AND iPhone TESTS"
    assert visuals.smart_upper("ISRO launch") == "ISRO LAUNCH"


def test_uppercase_packs_keep_tvs_in_the_browser():
    from playwright.sync_api import sync_playwright

    comp = _comp("bold-kinetic", [{"kind": "hook", "start": 0, "end": 1.0, "title": "TVs ARE CHEATING?", "emoji": "",
                                   "bg": {"type": "gradient", "colors": ["#111111", "#222222", "#333333"], "seed": 1},
                                   "beats": [[0, 1.0]], "visual": None,
                                   "motion": {"enter": "slam", "transition": "cut", "emphasis": "pulse"}}])
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--allow-file-access-from-files"])
        try:
            page = browser.new_page(viewport={"width": 270, "height": 480})
            page.goto((htmlvideo.TEMPLATES / "reel.html").as_uri())
            page.wait_for_function("typeof build === 'function'")
            page.evaluate("c => prepare(c)", comp)
            page.evaluate("c => build(c)", comp)
            cases = page.evaluate("() => [...document.querySelectorAll('.title .w')].map(w => "
                                  "[w.textContent, getComputedStyle(w).textTransform])")
        finally:
            browser.close()
    assert ["TVs", "none"] in cases and ["ARE", "uppercase"] in cases


# ---------------------------------------------------------------- 6 research score counts backed scenes

def test_research_score_counts_how_many_scenes_it_backs():
    base = {"points": 83.9, "breakdown": [], "why": "5 facts from 1 source(s), 3 with a number"}
    pts, br, why = scoring.research_coverage(base, [0.639, 0.727, 0.145, 0.149, 0.076])  # run 16
    assert pts == pytest.approx(0.6 * 83.9 + 0.4 * 40, abs=0.1) and "2 of 5 scenes" in why
    assert scoring.research_coverage(base, [0.7, 0.5])[0] == pytest.approx(0.6 * 83.9 + 40, abs=0.1)
    assert scoring.research_coverage(base, [])[0] == 83.9

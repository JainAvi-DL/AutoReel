"""Runs 18-20 review: parallel render, fact checks, research sense check, visuals, photos,
the sound director and supervisor, QA at every stage, and the director."""
import json
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from reelforge import (decisions, factcheck, htmlvideo, icons, library, media, orchestrator, qa, research,
                       scoring, sound, styles, visuals)
from reelforge.stages import director, metadata, video

ICONS = icons.available()
SFX = bool(library.sfx_path("whoosh"))


def _ctx(tmp_path=None, cfg=None):
    logs = []
    return SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m),
                           logs=logs, workdir=tmp_path, cfg=cfg or {}, step=lambda *a, **k: None)


def _wav(path: Path, pieces: list[tuple[float, float]], sr: int = 48000) -> Path:
    parts = [amp * np.sin(2 * np.pi * 220 * np.arange(int(sr * s)) / sr) for s, amp in pieces]
    mono = (np.concatenate(parts) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(mono[:, None], 2, axis=1).tobytes())
    return path


# ---------------------------------------------------------------- point 2: parallel rendering

def test_render_workers_setting():
    assert htmlvideo.render_workers(1800, 1) == 1
    assert htmlvideo.render_workers(1800, "3") == 3
    assert htmlvideo.render_workers(1800, "nonsense") == 1
    assert htmlvideo.render_workers(100, 3) == 1        # a short clip: starting browsers costs more
    assert htmlvideo.render_workers(1800, 99) == htmlvideo.MAX_WORKERS
    assert 1 <= htmlvideo.render_workers(1800, "auto") <= 5   # 5 on 12+ threads (runs 24-26 benchmark)


def _small_comp():
    theme = ["#7c3aed", "#ec4899", "#0ea5e9"]
    scenes = []
    for i in range(4):
        scenes.append({"i": i, "kind": "hook" if i == 0 else "scene", "start": float(i), "end": float(i + 1),
                       "title": f"Scene number {i}", "emoji": "", "beats": [[float(i), float(i + 1)]],
                       "bg": {"type": "gradient", "colors": theme, "seed": i}, "visual": None,
                       "motion": {"enter": "pop", "transition": "cut" if i == 0 else "crossfade", "emphasis": "pulse"}})
    return {"width": 270, "height": 480, "fps": 10, "duration": 4.0, "transition": 0.2,
            "theme": {"colors": theme, "accent": "#ffd60a"},
            "show": {"titles": True, "emoji": False, "progress": True, "robot": False},
            "captions": {"mode": "phrase", "spans": [[0.0, 3.9, "Ek caption yahan"]]}, "scenes": scenes,
            "style": styles.style_spec("neon-data", theme, "#ffd60a")}


def _gray_frames(path: Path) -> np.ndarray:
    raw = subprocess.run([htmlvideo.FFMPEG, "-loglevel", "error", "-i", str(path), "-vf", "scale=54:96,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 96, 54).astype(np.float32)


def test_two_browsers_draw_the_same_video_as_one(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(4.2, 0.2)])
    one, two = tmp_path / "one.mp4", tmp_path / "two.mp4"
    a = htmlvideo.render(_small_comp(), wav=wav, out=one, total=4.0, fps=10, workers=1, thumb=tmp_path / "t1.jpg")
    b = htmlvideo.render(_small_comp(), wav=wav, out=two, total=4.0, fps=10, workers=2, thumb=tmp_path / "t2.jpg")
    assert a["workers"] == 1 and b["workers"] == 2 and b["frames"] == 40
    fa, fb = _gray_frames(one), _gray_frames(two)
    assert len(fa) == len(fb) == 40
    assert np.abs(fa - fb).mean(axis=(1, 2)).max() < 2.0          # only encoder noise
    assert (tmp_path / "t2.jpg").exists() and not list(tmp_path.glob("two_part*"))   # parts cleaned up
    probe = subprocess.run([htmlvideo.FFMPEG, "-i", str(two)], capture_output=True).stderr.decode(errors="ignore")
    assert "Audio:" in probe and "00:00:04.0" in probe


def test_a_failing_worker_stops_the_render(tmp_path):
    broken = _small_comp()
    broken["scenes"] = "not a list"
    with pytest.raises(Exception):
        htmlvideo.render(broken, wav=_wav(tmp_path / "v.wav", [(2.2, 0.0)]), out=tmp_path / "x.mp4", total=2.0,
                         fps=10, workers=2)


# ---------------------------------------------------------------- point 3: fact checks

FACTS = {"research": {"facts": [
    {"text": "It's been ten years since Geoffrey Hinton famously told the world we should stop training radiologists."},
    {"text": "Even for the strongest model we tested, only 13 out of 70 full CT reports came back without a major "
             "clinically actionable error (81.4% had at least one major error)."},
    {"text": "The European Union fined Apple €1.84 billion (approximately $2 billion) in March 2024."},
    {"text": "Hotd0g is a sandbox escape for iOS 15.0 to 27.3 (RC)."},
    {"text": "openpilot now supports 335 cars from 26 brands and was trained on 10 million minutes of driving."}]},
    "source_trend": "10 years after 'stop training radiologists'"}


def _problems(*lines):
    return scoring.claim_problems([(f"line {k}", t) for k, t in enumerate(lines)], FACTS)


def test_years_that_are_not_in_the_notes_are_flagged():
    probs = _problems("2014 mein kaha gaya tha ki AI radiologists ko replace karega.")
    assert probs and probs[0].startswith(scoring.NUMBER_FAIL) and "'2014'" in probs[0]
    assert not _problems("Geoffrey Hinton ne 10 saal pehle kaha tha, radiologist training band kardo.")
    assert not _problems("March 2024 mein EU ne fine lagaya.")


def test_amounts_need_the_same_currency_and_value():
    assert not _problems("EU ka 2 billion dollar ka fine.", "Apple par €1.84 billion ka fine.")
    probs = _problems("2 Billion Euro Fine")
    assert probs and probs[0].startswith(scoring.CURRENCY_FAIL) and "$2 billion" in probs[0]
    assert _problems("Apple par 5 billion dollar ka fine laga.")[0].startswith(scoring.NUMBER_FAIL)


def test_versions_percentages_and_qualifiers():
    assert "'17.3" in _problems("Ye iOS 15 se 17.3 tak ke versions mein kaam karta hai.")[0]
    assert not _problems("iOS 15 se 27.3 tak.")
    assert not _problems("81% se zyada reports mein major clinical errors nikle.")      # 81.4 is over 81
    assert not _problems("Over 300 cars support karta hai, 26 brands ki 335 cars.")
    assert not _problems("10 million minutes ka data, 70 complex CT reports.")
    assert _problems("90% reports galat the.")
    # not claims: small counts, durations, 4K, 0-day, versions with a capitalised name
    assert not _problems("3 steps mein samjho, 4K screen, zero-day aur 0-day, OpenPilot 1.0, 24/7 on.")


def test_first_person_research_claims_are_flagged():
    assert factcheck.first_person_claims(["Lekin jab humne AI models ko real CT scan reports par test kiya"])
    assert factcheck.first_person_claims(["We tested top AI models on complex CT scans"])
    assert factcheck.first_person_claims(["our research shows it"])
    assert not factcheck.first_person_claims(["Researchers ne 70 reports test kiye", "Chaliye check karte hain"])
    probs = _problems("Jab humne AI ko test kiya, result chaukane wale the.")
    assert any(p.startswith(scoring.FIRST_PERSON_FAIL) for p in probs)


def test_run_20_script_is_blocked_and_sent_back():
    sc = {"hook": "2014 mein kaha gaya tha ki AI radiologists ko replace karega. Kya sach hai?",
          "hook_on_screen": "AI Radiologist replacement?", "cta": "Comments mein batao.", "cta_on_screen": "Batao",
          "scenes": [{"narration": "Lekin jab humne AI models ko real CT scan reports par test kiya, toh result "
                                   "chaukane wale the aur sab hairan the.", "on_screen_text": "AI vs Real CT"}] * 4}
    cfg = {"channel": {"language": "Hindi"}, "script": {"target_seconds": 50, "min_scenes": 4, "max_scenes": 8}}
    _, failed = scoring.script_checks(sc, cfg, FACTS)
    blocking = [f for f in failed if f.startswith(scoring.BLOCKING_CHECKS)]
    assert any(f.startswith(scoring.NUMBER_FAIL) for f in blocking)
    assert any(f.startswith(scoring.FIRST_PERSON_FAIL) for f in blocking)


def test_caption_check_uses_the_script_and_research():
    sc = {"hook": "10 saal pehle Hinton ne kaha tha.", "scenes": [{"narration": "81% reports galat.",
                                                                   "on_screen_text": "81% errors"}], "cta": "Batao."}
    bad = metadata.caption_problems({"title": "AI fails", "caption": "Back in 2014 we tested AI. 81% failed!"}, FACTS, sc)
    assert any(p.startswith(scoring.NUMBER_FAIL) for p in bad) and any(p.startswith(scoring.FIRST_PERSON_FAIL) for p in bad)
    assert not metadata.caption_problems({"title": "AI fails", "caption": "Researchers found 81% failed. Agree?"},
                                         FACTS, sc)


# ---------------------------------------------------------------- point 4: research sense check

SOURCE = ("Gemini Decisions API lets developers score decisions with reasoning models. Teams evaluate input, call the "
          "API across video, audio and text, check scores and build agents. The API is part of Google AI Studio. ") * 6
HORROR = ("Gemini Home Entertainment is an analog horror web series released on YouTube. Each episode presents found "
          "footage of creatures in a home video style. The series follows the abode and its horror. ") * 6
AGENTS = ("An AI agent uses reasoning models to make decisions. Developers build agents that call an API, check input "
          "and evaluate scores across text, audio and video tasks. ") * 6


def test_a_page_that_only_shares_a_name_is_another_subject():
    prof = factcheck.topic_profile({"topic": "Gemini Decision 2: Why AI Reasoning is Hitting a Wall"})
    why = factcheck.off_subject("Gemini Home Entertainment", HORROR, SOURCE, prof)
    assert why and why.startswith("different subject")
    assert factcheck.off_subject("AI agent", AGENTS, SOURCE, prof) is None


def test_a_two_word_topic_term_must_be_on_the_page():
    prof = factcheck.topic_profile({"topic": "How AI is Creating a 'Tech Debt' Crisis"})
    assert "tech debt" in prof["topic"]
    assert "tech debt" in factcheck.off_subject("Debt crisis", "A debt crisis is when a country cannot pay. " * 20,
                                                "AI tools and tech debt in software security " * 20, prof)
    assert factcheck.off_subject("Technical debt", "Technical debt is the cost of rework in software. " * 20,
                                 "AI tools find tech debt in software and the cost of rework " * 20, prof) is None


def test_research_keeps_pages_about_the_trend_and_rejects_the_rest():
    topic = {"topic": "Gemini Decision 2: Why AI Reasoning is Hitting a Wall", "source_trend": "Gemini Decision 2"}
    prof = factcheck.topic_profile(topic)
    verdict = {"score": 0.8}
    pages = [{"title": "Gemini Decision 2", "url": "https://blog", "text": SOURCE, "trusted": True, "verdict": verdict},
             {"title": "Gemini Home Entertainment", "url": "https://w/horror", "text": HORROR, "trusted": False,
              "verdict": {"score": 0.89}},
             {"title": "AI agent", "url": "https://w/agent", "text": AGENTS, "trusted": False, "verdict": {"score": 0.6}}]
    rejected = []
    out = research._facts_from_pages(pages, topic, prof, 4, rejected)
    assert [s["url"] for s in out["sources"]][0] == "https://blog"
    assert "https://w/horror" not in [s["url"] for s in out["sources"]]
    assert any(r["url"] == "https://w/horror" and r["reason"].startswith("different subject") for r in rejected)


# ---------------------------------------------------------------- point 5: visuals

@pytest.mark.skipif(not ICONS, reason="icon library not fetched")
def test_icons_follow_the_meaning():
    assert icons.match("option") is None                    # no Mac ⌥ key for "nuclear option"
    assert icons.match("nuclear")["name"] == "radiation"
    data = visuals.headline_data("Missing integrity check")
    assert data["keyword"] == "Missing" and data["icon_name"] in ("shield-x", "circle-x")
    assert visuals.headline_data("Not ready yet")["icon_name"] == "circle-x"
    assert visuals.headline_data("Encryption check working")["icon_name"] != "circle-x"


def test_number_cards_skip_zero_and_get_a_real_label():
    n = factcheck.best_number("only 13 out of 70 full CT reports came back clean (81.4% had at least one major error).")
    assert n["value"] == "81.4" and n["label"] == "major error"
    assert factcheck.best_number("Note: as of writing, Hotd0g is a 0 day.") is None


def _scene_script(title, narration):
    return {"hook": "Hook yahan.", "hook_on_screen": "HOOK", "cta": "Follow.", "cta_on_screen": "FOLLOW",
            "scenes": [{"narration": narration, "on_screen_text": title, "visual_keyword": "x", "visual": "auto"}]}


def test_a_vs_title_becomes_a_versus_card():
    plan = visuals.plan_visuals({"topic": "AI radiology", "research": {"facts": []}},
                                _scene_script("AI vs Real CT", "Jab AI ko real CT scan reports diye gaye, result alag tha."),
                                {"visuals": {"supervisor_enabled": True}}, [False] * 3)
    entry = plan[1]
    kinds = [o["name"] for o in entry["options"] if not o["rejected"]]
    assert "versus" in kinds
    vs = next(c for c in [entry] + entry["approved"] if c["kind"] == "versus")
    assert vs["data"]["left"]["title"] == "AI" and vs["data"]["right"]["title"] == "Real CT"


def test_a_concept_of_figure_of_speech_words_loses_points():
    sc = _scene_script("Not ready yet", "Medical field mein accuracy life and death ka sawaal hai. AI ka 'black box' "
                                        "abhi insani jaan ke liye taiyaar nahi.")
    topic = {"topic": "The End of AI Radiologist Hype", "research": {"facts": []}}
    plan = visuals.plan_visuals(topic, sc, {}, [False] * 3)
    concept = next(o for o in plan[1]["options"] if o["name"] == "concept")
    grounded = visuals._candidates(topic, sc["scenes"][0], "AI radiologist medical accuracy errors", None, False, [],
                                   {}, None)
    vague = next(c for c in grounded if c["kind"] == "concept")
    assert vague["data"]["grounded"] < 2 and concept["points"] < 80


def test_beat_phrases_are_spoken_key_words():
    assert visuals.beat_phrase("file bookmarks handle karta hai,".split()) == "file bookmarks handle"
    assert visuals.beat_phrase("Qwen-Drive jaise models ko peeche chhod diya.".split()) == "Qwen-Drive"
    assert visuals.beat_phrase("par wahan ek integrity check missing hai.".split(), avoid="Missing integrity check") is None
    assert visuals.beat_phrase("ka sawaal hai. AI ka abhi".split()) is None            # nothing specific


def test_fill_beats_gives_every_beat_its_own_card():
    words = "Apple ka siriactionsd service file bookmarks handle karta hai par wahan ek check missing hai".split()
    times = [(k * 0.5, k * 0.5 + 0.45) for k in range(len(words))]
    plan = [None, {"scene_index": 1, "kind": "headline", "data": {"text": "Missing integrity check"}, "alternates": []}]
    beats = [[(0, 1)], [(0.0, 2.0), (2.0, 4.5), (4.5, 8.0)]]
    scenes = [{"title": "HOOK"}, {"title": "Missing integrity check"}]
    added = visuals.fill_beats(plan, beats, words, times, scenes)
    cards = [a["data"]["text"] for a in plan[1]["alternates"]]
    assert added == 1 and cards == ["file bookmarks handle"]      # beat 2 only repeats the title: stop there
    assert plan[1]["alternates"][0]["beat_card"] and plan[1]["alternates"][0]["data"]["beat"] == 1


# ---------------------------------------------------------------- point 6: photos

def test_book_scans_are_not_photos():
    assert media.is_book_scan({"title": "coyote from 'Report of an expedition down the Zuni'", "tags": []})
    assert media.is_book_scan({"title": "x", "tags": ["bookid:report1853"]})
    assert media.is_book_scan({"title": "x", "page": "https://flickr.com/photos/britishlibrary/1"})
    assert not media.is_book_scan({"title": "Doctor reading a CT scan", "tags": ["medical", "hospital"]})


def test_abstract_words_do_not_search_photos():
    assert video.photo_query("medical report") == "medical"
    assert video.photo_query("error data screen") == "screen"


def test_a_book_scan_is_never_chosen(tmp_path, monkeypatch):
    items = [{"provider": "openverse", "url": "https://x/coyote.jpg", "title": "coyote from 'Medical Report of 1853'",
              "tags": ["medical"], "width": 2000, "height": 3000, "licence": "PDM", "page": "p", "creator": ""}]
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: items)
    monkeypatch.setattr(media, "_polite", lambda *a: None)
    assert media.find_photo(_ctx(), "medical report", "scene 1", tmp_path) is None


def test_light_packs_skip_the_photo_search(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(video, "_free_photo", lambda *a, **k: called.append(a) or None)
    ctx = _ctx(tmp_path)
    found, _ = video.add_free_photos(ctx, [0, 1], [None, None], [{}, {}], ["a", "b"], tmp_path, 270, 480,
                                     {"free_photo_seconds": 30}, "html", "editorial-light", [], tmp_path)
    assert found == 0 and not called and any("white tint" in m for m in ctx.logs)
    video.add_free_photos(ctx, [0, 1], [None, None], [{}, {}], ["a", "b"], tmp_path, 270, 480,
                          {"free_photo_seconds": 30, "max_free_photos": 4}, "html", "neon-data", [], tmp_path)
    assert len(called) == 2


# ---------------------------------------------------------------- sound director and supervisor

def _sfx_comp(n_scenes=8, gap=1.2):
    scenes = [{"i": i, "kind": "hook" if i == 0 else "scene", "start": i * gap, "end": (i + 1) * gap,
               "motion": {"transition": "cut" if i == 0 else "whip"},
               "visual": {"kind": "number_card", "data": {}}} for i in range(n_scenes)]
    return {"scenes": scenes, "duration": n_scenes * gap, "style": {"pack": "editorial-light"}}


def test_sound_director_spaces_thins_and_follows_notes():
    ctx = _ctx()
    comp = _sfx_comp()
    plan = sound.plan_sound(ctx, comp, "editorial-light", {"sfx_volume": 0.4})
    times = sorted(t for t, _n, _g in plan["events"])
    assert all(b - a >= sound.MIN_GAP for a, b in zip(times, times[1:]))
    assert all(sum(1 for t in times if s <= t < s + 10) <= sound.STYLES["editorial-light"]["per_10s"] for s in times)
    assert plan["volume"] == pytest.approx(0.3) and plan["dropped"]
    quiet = sound.plan_sound(ctx, comp, "editorial-light", {"sfx_volume": 0.4}, notes={0: "none"})
    assert not any(t < 1.1 for t, _n, _g in quiet["events"])   # scene 1's whoosh starts at 1.12 s
    assert any("sound plan" in m for m in ctx.logs)


@pytest.mark.skipif(not SFX, reason="sound effects not generated")
def test_sound_supervisor_turns_down_an_effect_that_covers_a_word(tmp_path):
    voice = _wav(tmp_path / "v.wav", [(3.0, 0.05)])          # a quiet voice (-29 dBFS): the boom is louder
    plan = {"events": [(1.0, "boom", 1.0)], "volume": 1.0, "dropped": []}
    first = sound.mix(voice, tmp_path / "m.wav", plan, 3.0)
    assert first["masked"]
    ctx = _ctx(tmp_path)
    fixed = sound.supervise_mix(ctx, voice, tmp_path / "m.wav", plan, 3.0)
    assert fixed["fixed"] == 1 and fixed["plan"]["events"][0][2] < 1.0
    assert any("Sound supervisor" in m for m in ctx.logs)


def test_sound_review_scores_the_mix(tmp_path):
    voice = _wav(tmp_path / "v.wav", [(0.1, 0.0), (3.0, 0.3)])
    ctx = _ctx(tmp_path)
    rep = sound.review(ctx, voice, {"placed": 3, "masked": [], "plan": {"dropped": []}},
                       {"after": -14.2, "true_peak": -1.6}, -14.0, -1.5, words=9)
    assert rep["passed"] == rep["total"] and rep["points"] >= 95    # -14.2 LUFS is 0.2 off target
    assert ctx.decisions.scorecard["parts"]["sound"]["points"] == rep["points"]
    bad = sound.review(ctx, voice, {"placed": 3, "masked": [(1.0, "boom", -10, -12)], "plan": {"dropped": []}},
                       {"after": -20.0, "true_peak": 0.5}, -14.0, -1.5, words=9)
    assert bad["points"] < 60 and "effects never cover a word" in " ".join(bad["failed"])


# ---------------------------------------------------------------- QA reviewer

def test_qa_review_logs_saves_and_flags(tmp_path):
    ctx = _ctx(tmp_path)
    rep = qa.review(ctx, "script", [qa.check("facts match the research", False, "'2014' (hook)", blocking=True),
                                    qa.check("length", True, "120 words")])
    assert rep["points"] == 50 and rep["passed"] == 1
    assert json.loads((tmp_path / "qa.json").read_text(encoding="utf-8"))["script"]["points"] == 50
    assert qa.flags(tmp_path) == ["QA (script): facts match the research: '2014' (hook)"]
    assert any(m.startswith("[points] qa · script QA") for m in ctx.logs)


def test_visual_qa_finds_held_cards():
    plan = [None, {"scene_index": 1, "kind": "headline", "alternates": []},
            {"scene_index": 2, "kind": "number_card", "alternates": [{"kind": "headline", "beat_card": True}]}]
    beats = [[(0, 1)], [(1, 4), (4, 7), (7, 10)], [(10, 13), (13, 16)]]
    checks = {c["name"]: c for c in qa.visual_checks(plan, beats, [{}, {"title": "Missing check"}, {}])}
    assert not checks["no card held for 3+ beats"]["ok"] and "Missing check" in checks["no card held for 3+ beats"]["detail"]
    assert checks["every beat changes the picture"]["points"] == pytest.approx(60.0)


def test_render_qa_reads_the_finished_video(tmp_path):
    out = tmp_path / "r.mp4"
    htmlvideo.render(_small_comp(), wav=_wav(tmp_path / "v.wav", [(4.2, 0.2)]), out=out, total=4.0, fps=10)
    stats = qa.video_stats(out, htmlvideo.FFMPEG)
    assert stats["has_audio"] and abs(stats["duration"] - 4.0) < 0.2 and stats["black_frames"] == 0
    checks = {c["name"]: c for c in qa.render_checks(stats, 4.0)}
    assert checks["video and audio streams"]["ok"] and checks["duration matches the voice"]["ok"]
    assert not qa.render_checks({**stats, "duration": 2.0}, 4.0)[1]["ok"]


def test_trends_qa_reports_dead_sources():
    topics = [{"topic": "A", "url": "u", "research": {"facts": [{}] * 5}},
              {"topic": "B", "url": "", "research": {"facts": [{}] * 2}}]
    checks = {c["name"]: c for c in qa.trends_checks({"source_counts": {"reddit": 0, "hackernews": 12}}, topics)}
    assert not checks["trend sources answered"]["ok"] and "reddit" in checks["trend sources answered"]["detail"]
    assert checks["every topic has a trend link"]["points"] == 50


# ---------------------------------------------------------------- the director

def test_beat_text_must_be_spoken_in_that_beat():
    spoken = "Apple ka siriactionsd service file bookmarks handle karta hai".split()
    assert director._beat_text_problem("File bookmarks", spoken) is None
    assert "not spoken" in director._beat_text_problem("Hidden backdoor", spoken)
    assert "number" in director._beat_text_problem("2 billion bookmarks", spoken)
    assert director._beat_text_problem("one two three four five six", spoken)


def _edit_fixture():
    words = "Apple ka siriactionsd service file bookmarks handle karta hai par check missing hai".split()
    times = [(k * 0.5, k * 0.5 + 0.45) for k in range(len(words))]
    entry = {"scene_index": 1, "kind": "headline", "label": "Kinetic headline", "data": {"text": "Missing check"},
             "alternates": [], "approved": [{"kind": "versus", "label": "Versus card", "renderer": "native",
                                              "data": {"left": {"title": "A"}, "right": {"title": "B"}}}]}
    beats = [[(0, 1)], [(0.0, 2.0), (2.0, 4.5), (4.5, 7.5)]]
    scenes = [{"kind": "hook", "title": "HOOK", "start": 0, "end": 1},
              {"kind": "scene", "title": "Missing check", "start": 0, "end": 7.5}]
    return words, times, [None, entry], beats, scenes


def test_director_changes_are_checked_before_they_are_applied():
    words, times, plan, beats, scenes = _edit_fixture()
    data = {"changes": [
        {"action": "beat_text", "scene": 1, "beat": 1, "value": "file bookmarks", "why": "say what it handles"},
        {"action": "beat_text", "scene": 1, "beat": 2, "value": "secret backdoor", "why": "drama"},
        {"action": "swap_visual", "scene": 1, "beat": 0, "value": "map", "why": "show a map"},
        {"action": "swap_visual", "scene": 1, "beat": 0, "value": "versus", "why": "a contrast"},
        {"action": "sfx", "scene": 1, "beat": 0, "value": "less", "why": "calm"},
        {"action": "sfx", "scene": 1, "beat": 0, "value": "loud", "why": "?"}]}
    options, notes = director.apply_edit(_ctx(), data, plan, beats, words, times, scenes)
    ok = [o["name"] for o in options if not o["rejected"]]
    assert ok == ["beat_text scene 1 beat 1: file bookmarks", "swap_visual scene 1: versus", "sfx scene 1: less"]
    assert plan[1]["kind"] == "versus" and plan[1]["alternates"][0]["data"]["text"] == "file bookmarks"
    assert notes == {1: "less"}
    assert "not spoken" in next(o["why"] for o in options if "secret" in o["name"])


def test_edit_summary_shows_pictures_and_spoken_words():
    words, times, plan, beats, scenes = _edit_fixture()
    text = director.edit_summary(scenes, plan, beats, words, times, [[0.5, "boom"]], "Neon Data")
    assert "other approved visuals (planner points): versus" in text and "repeats beat 0" in text
    assert "file bookmarks" in text and "main visual headline" in text


def test_director_cannot_swap_to_a_much_weaker_visual():
    words, times, plan, beats, scenes = _edit_fixture()
    plan[1]["score"] = 88.5
    plan[1]["approved"][0]["score"] = 64.5          # run 20: source page 88.5 -> concept 64.5
    data = {"changes": [{"action": "swap_visual", "scene": 1, "beat": 0, "value": "versus", "why": "variety"}]}
    options, _ = director.apply_edit(_ctx(), data, plan, beats, words, times, scenes)
    assert options[0]["rejected"] and "points worse" in options[0]["why"] and plan[1]["kind"] == "headline"


def _story(points, verdict, fixes=()):
    return {"scores": {k: points for k in director.STORY_WEIGHTS}, "overall": points, "verdict": verdict,
            "big_picture": "x", "notes": ["a note"], "fixes": list(fixes)}


def test_director_rewrite_is_kept_only_when_better_and_clean(tmp_path, monkeypatch):
    cfg = {"channel": {"language": "Hindi"}, "critic": {"min_score": 65},
           "script": {"target_seconds": 50, "min_scenes": 1, "max_scenes": 8}, "director": {"min_score": 70}}
    topic = {"topic": "AI radiologists", "research": FACTS["research"]}
    original = {"hook": "AI aur radiologists ki kahani", "hook_on_screen": "AI", "cta": "Batao.", "cta_on_screen": "B",
                "scenes": [{"narration": "Hinton ne 10 saal pehle kaha tha ki training band karo.",
                            "on_screen_text": "Hinton"}]}
    rewrite = {**original, "hook": "Kya AI sach mein radiologists ki jagah lega?"}
    answers = iter([_story(60, "revise", ["Hook mein sawaal poochho"]), _story(82, "approve")])
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (next(answers), "gemini"))
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (rewrite, "gemini"))
    monkeypatch.setattr(orchestrator.critic, "review", lambda *a, **k: (
        {"overall": 84, "verdict": "approve", "fixes": [], "scores": {}}, "gemini"))
    monkeypatch.setattr(orchestrator.db, "q", lambda *a, **k: [])
    ctx = _ctx(tmp_path, cfg)
    best = {"topic": topic, "script": original, "review": {"overall": 80, "verdict": "approve", "fixes": []},
            "checks_failed": [], "provider": "gemini"}
    out = orchestrator.direct_story(ctx, best, {}, None)
    assert out["script"]["hook"] == rewrite["hook"] and out["director_rewrite"]
    assert ctx.director_story["points"] == 82 and ctx.decisions.scorecard["parts"]["director"]["points"] == 82
    # A rewrite that brings in a wrong year is never kept, however well the director likes it.
    answers2 = iter([_story(60, "revise", ["Add the year"]), _story(95, "approve")])
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (next(answers2), "gemini"))
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (
        {**original, "hook": "2014 mein Hinton ne kaha tha"}, "gemini"))
    out2 = orchestrator.direct_story(_ctx(tmp_path, cfg), best, {}, None)
    assert out2["script"] is original
    # Run 20: the original says 2014 and "humne test kiya"; a clean rewrite wins even though the
    # critic only says "revise" (83) and the director scores it about the same.
    wrong = {**original, "hook": "2014 mein kaha gaya tha ki AI radiologists ko replace karega."}
    blocked_best = {**best, "script": wrong, "checks_failed": scoring.script_checks(wrong, cfg, topic)[1]}
    assert any(f.startswith(scoring.NUMBER_FAIL) for f in blocked_best["checks_failed"])
    answers3 = iter([_story(83, "revise", ["Use '10 saal pehle'"]), _story(83, "approve")])
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (next(answers3), "gemini"))
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (rewrite, "gemini"))
    monkeypatch.setattr(orchestrator.critic, "review", lambda *a, **k: (
        {"overall": 83, "verdict": "revise", "fixes": [], "scores": {}}, "gemini"))
    out3 = orchestrator.direct_story(_ctx(tmp_path, cfg), blocked_best, {}, None)
    assert out3["script"]["hook"] == rewrite["hook"]


def test_director_offline_changes_nothing(tmp_path):
    ctx = _ctx(tmp_path, {"director": {}})
    best = {"topic": {"topic": "x"}, "script": {"hook": "h", "scenes": []}, "review": {"overall": 70}}
    assert orchestrator.direct_story(ctx, best, {}, None) is best
    assert any("not reviewed" in m for m in ctx.logs)


def test_pipeline_runs_director_sound_and_render_qa(tmp_path, monkeypatch):
    wav = _wav(tmp_path / "voice.wav", [(0.2, 0.0), (2.6, 0.3)])
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.8, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    edit = {"scores": {k: 80 for k in director.EDIT_WEIGHTS}, "overall": 80, "notes": ["fine"],
            "changes": [{"action": "sfx", "scene": 1, "beat": 0, "value": "less", "why": "calm"}]}
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (edit, "gemini"))
    logs = []

    class Ctx:
        cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "html",
                         "use_stock_video": False, "crf": 30, "transition_seconds": 0, "render_workers": 1,
                         "gpu": "off"},
               "design": {"style_pack": "neon-data", "presenter": False, "gpu_transitions": False},
               "media": {"sfx": True, "free_photos": False, "source_page": False},
               "channel": {"language": "Hindi"}}
        workdir = tmp_path
        decisions = decisions.Decisions(log=logs.append)

        def step(self, *a, **k): pass
        def log(self, msg, *a, **k): logs.append(msg)
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass

    script = {"hook": "Aapka TV.", "hook_on_screen": "TV", "hook_style": "question", "loop_line": "",
              "scenes": [{"narration": "Aapka smart TV sab jaanta hai yaar.", "on_screen_text": "Smart TV",
                          "visual_keyword": "tv", "emoji": ""}],
              "cta": "Follow karo.", "cta_on_screen": "FOLLOW"}
    result = video.render(Ctx(), {"topic": "Smart TV", "research": {"facts": []}}, script, "t")
    assert result["engine"] == "html"
    assert result["plan"]["director"]["applied"] == ["sfx scene 1: less"]
    report = qa.load(tmp_path)
    assert {"visuals", "sound", "render"} <= set(report)
    assert any(m.startswith("[points] director · edit review") for m in logs)
    assert any(m.startswith("[points] audio · sound plan") for m in logs)

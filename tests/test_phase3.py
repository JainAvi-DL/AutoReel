"""Phase 3: free asset library, style packs, motion plan, icons, free media and sound effects."""
import base64
import hashlib
import json
import re
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from reelforge import decisions, htmlvideo, icons, library, media, styles, visuals
from reelforge.stages import metadata, video

LIB_READY = library.status()["ready"]
needs_library = pytest.mark.skipif(not LIB_READY, reason="run: python -m reelforge.library fetch")


def _ctx():
    logs = []
    return SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m),
                           logs=logs)


def _wav(path: Path, seconds: float, amp: float = 0.0, sr: int = 48000) -> Path:
    t = np.arange(int(sr * seconds)) / sr
    mono = (amp * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(mono[:, None], 2, axis=1).tobytes())
    return path


# ---------------------------------------------------------------- library

def test_integrity_check_accepts_only_the_published_hash():
    data = b"free fonts"
    good = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    assert library.verify_integrity(data, good)
    assert not library.verify_integrity(data + b"!", good)
    assert not library.verify_integrity(data, "md5-abc")


def test_font_faces_keep_wanted_subsets_and_point_at_local_files():
    css = """
    @font-face { font-family: 'Anton'; font-weight: 400; font-display: swap;
      src: url(./files/anton-latin-400-normal.woff2) format('woff2'), url(./files/anton-latin-400-normal.woff) format('woff'); }
    @font-face { font-family: 'Anton'; font-weight: 400; font-display: swap;
      src: url(./files/anton-cyrillic-400-normal.woff2) format('woff2'); }
    @font-face { font-family: 'Anton'; font-weight: 400; font-display: swap;
      src: url(./files/anton-devanagari-400-normal.woff2) format('woff2'); }
    """
    files = {"anton-latin-400-normal.woff2", "anton-cyrillic-400-normal.woff2", "anton-devanagari-400-normal.woff2"}
    faces = library.font_faces(css, "anton", files)
    assert [s for s, _ in faces] == ["latin", "devanagari"]  # cyrillic is not needed
    block = faces[0][1]
    assert "src: url(files/anton-latin-400-normal.woff2) format('woff2');" in block
    assert "font-display: block;" in block  # never render a frame with a fallback font


def test_svg_inner_drops_comments_and_the_tabler_bounding_box():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><!-- license -->'
           '<path stroke="none" d="M0 0h24v24H0z" fill="none"/><circle cx="12" cy="12" r="9" /></svg>')
    assert library.svg_inner(svg) == '<circle cx="12" cy="12" r="9" />'


def test_sound_effects_are_generated_the_same_every_time_and_never_clip():
    a, b = library.synth_sfx(), library.synth_sfx()
    assert set(a) == {"whoosh", "pop", "tick", "ding", "boom", "swish"}
    for name in a:
        assert np.array_equal(a[name], b[name])
        assert 0.5 < float(np.max(np.abs(a[name]))) <= 0.9 + 1e-6


@needs_library
def test_library_has_fonts_icons_and_maps():
    st = library.status()
    assert st["fonts"] >= 20 and st["icons"] > 5000 and st["maps"] and st["sfx"] == 6
    assert not st["needs_credit"]  # the default library needs no credit lines
    assert library.fonts_css_uri().startswith("file:///")


def _families(stack: str) -> list[str]:
    return re.findall(r"'([^']+)'", stack)


@needs_library
def test_every_font_a_pack_names_is_in_the_library():
    have = set(library.status()["font_families"])
    for pid, p in styles.PACKS.items():
        for stack in p["fonts"].values():
            for fam in _families(stack):
                assert fam in have, f"{pid}: font '{fam}' is not in the library"


# ---------------------------------------------------------------- style packs and motion

TUTORIAL = ({"topic": "How to install Python step by step", "angle": "beginner guide"},
            {"hook": "Python install karna hai?", "scenes": [{"on_screen_text": "Step 1: download"}]})


def test_fixed_style_pack_from_settings_wins():
    ctx = _ctx()
    cfg = {"design": {"style_pack": "bold-kinetic"}, "channel": {"language": "English"}}
    assert styles.choose_pack(ctx, cfg, *TUTORIAL, ["process"], recent=[]) == "bold-kinetic"
    rec = ctx.decisions.records[-1]
    assert rec["subject"] == "style pack" and "fixed in Settings" in rec["rule"]


def test_auto_pack_follows_the_topic_and_logs_every_option():
    ctx = _ctx()
    cfg = {"design": {"style_pack": "auto"}, "channel": {"language": "English"}}
    assert styles.choose_pack(ctx, cfg, *TUTORIAL, ["process", "terminal"], recent=[]) == "paper-tutorial"
    rec = ctx.decisions.records[-1]
    assert {o["name"] for o in rec["options"]} == set(styles.PACKS)
    assert any(line.startswith("[points] design · style pack: paper-tutorial") for line in ctx.logs)


def test_recent_reels_lower_a_packs_variety_points():
    cfg = {"design": {}, "channel": {"language": "English"}}

    def points(recent):
        ctx = _ctx()
        styles.choose_pack(ctx, cfg, *TUTORIAL, ["process"], recent=recent)
        return next(o["points"] for o in ctx.decisions.records[-1]["options"] if o["name"] == "paper-tutorial")

    assert points(["paper-tutorial", "paper-tutorial", "paper-tutorial"]) < points([]) - 25


def test_hindi_channels_get_the_hindi_friendly_pack_on_neutral_topics():
    ctx = _ctx()
    cfg = {"design": {}, "channel": {"language": "Hindi"}}
    topic, script = {"topic": "Ek ajeeb kahani"}, {"hook": "Suno", "scenes": []}
    assert styles.choose_pack(ctx, cfg, topic, script, ["headline"], recent=[]) == "desi-pop"


def test_packs_turned_off_in_settings_are_never_chosen():
    ctx = _ctx()
    cfg = {"design": {"packs": ["neon-data"]}, "channel": {"language": "Hindi"}}
    assert styles.choose_pack(ctx, cfg, *TUTORIAL, ["process"], recent=[]) == "neon-data"


@pytest.mark.parametrize("pack_id", list(styles.PACKS))
def test_motion_plan_never_repeats_a_move_back_to_back(pack_id):
    scenes = [{"i": i} for i in range(9)]
    plan = styles.plan_motion(_ctx(), pack_id, scenes, "same topic")
    assert plan == styles.plan_motion(_ctx(), pack_id, scenes, "same topic")  # deterministic
    assert plan[0]["transition"] == "cut"
    for a, b in zip(plan, plan[1:]):
        assert a["enter"] != b["enter"] and a["emphasis"] != b["emphasis"]
        if a["scene"] > 0:
            assert a["transition"] != b["transition"]
    for m in plan:
        for slot in ("enter", "transition", "emphasis"):
            assert m[slot] in styles.MOTION[slot] or m[slot] == "cut"


def test_every_motion_name_is_drawn_by_reel_js():
    js = (htmlvideo.TEMPLATES / "reel.js").read_text(encoding="utf-8")
    defaults = {"pop", "crossfade", "pulse"}  # the switch's default branch
    for slot, names in styles.MOTION.items():
        for name in names:
            if name.startswith("gl:"):  # GPU transitions are drawn by a downloaded shader, not a switch case
                assert name[3:] in library.GL_PICK, f"{name} is not in library.GL_PICK"
                continue
            assert f'case "{name}"' in js or name in defaults, f"reel.js has no {slot} '{name}'"


def test_style_spec_carries_fonts_colours_and_flags():
    paper = styles.style_spec("paper-tutorial", ["#111111", "#222222", "#333333"], "#ffd60a")
    assert paper["sketch"] and paper["light"] and paper["bg"] == "paper"
    assert "Permanent Marker" in paper["families"] and "Noto Sans Devanagari" in paper["families"]
    neon = styles.style_spec("neon-data", ["#111111", "#222222", "#333333"], "#ffd60a")
    assert neon["vars"]["--c1"] == "#111111" and neon["vars"]["--accent"] == "#ffd60a"  # theme colours
    assert not neon["light"] and styles.style_spec("nope", ["#1", "#2", "#3"], "#4")["pack"] == "neon-data"


# ---------------------------------------------------------------- icons

@pytest.mark.skipif(not icons.available(), reason="icon library not fetched")
def test_icons_use_names_and_checked_synonyms_and_refuse_weak_matches():
    assert icons.match("satellite")["name"] == "satellite"
    assert icons.match("phone")["name"] == "smartphone"
    assert icons.match("privacy")["name"] in ("shield-lock", "lock")
    for word in ("agar", "kyuki", "hai", "thing", "a", "door"):
        assert icons.match(word) is None  # no icon beats a wrong icon ("door" = far in Hinglish)
    assert not any(ch.isdigit() for ch in icons.match("error")["name"])  # run 14 showed a "404" icon


# ---------------------------------------------------------------- free media

def _comp_for_sfx():
    return {"duration": 6.0, "scenes": [
        {"kind": "hook", "start": 0.0, "motion": {"transition": "cut"}, "visual": None},
        {"kind": "scene", "start": 2.0, "motion": {"transition": "whip"},
         "visual": {"kind": "number_card", "data": {}}},
        {"kind": "scene", "start": 3.5, "motion": {"transition": "crossfade"},
         "visual": {"kind": "terminal", "data": {"lines": ["pip install x"]}}},
        {"kind": "cta", "start": 5.0, "motion": {"transition": "zoom"}, "visual": None}]}


def test_sound_effects_follow_the_motion_plan():
    events = media.sfx_events(_comp_for_sfx())
    names = [(round(t, 2), n) for t, n, _ in events]
    assert (0.02, "boom") in names and (1.92, "swish") in names and (2.15, "pop") in names
    assert (3.42, "whoosh") in names and any(n == "ding" for _, n in names)
    assert sum(1 for _, n in names if n == "tick") >= 4


def test_mixing_effects_under_a_loud_voice_never_clips(tmp_path):
    voice = _wav(tmp_path / "v.wav", 6.0, amp=0.95)
    out = tmp_path / "mix.wav"
    placed = media.mix_sfx(voice, out, _comp_for_sfx(), volume=1.0)
    with wave.open(str(out)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        assert w.getframerate() == 48000 and w.getnchannels() == 2
    assert placed >= 8 and int(np.max(np.abs(pcm.astype(np.int32)))) <= int(0.98 * 32767) + 1


def test_pages_that_are_walls_are_refused():
    body = "word " * 100
    assert media.page_usable("Just a moment...", body)[0] is False
    assert media.page_usable("Repo", "Please verify you are human to continue " + body)[0] is False
    assert media.page_usable("Repo", "too short")[0] is False
    assert media.page_usable("openai/whisper: speech recognition", body)[0] is True


def test_free_photo_search_falls_back_to_one_word_and_skips_unrelated_images(tmp_path, monkeypatch):
    queries = []

    def fake_search(q, limit=12):
        queries.append(q)
        if q.count(" ") > 1:
            return []  # Openverse finds nothing for the three-word query
        return [{"provider": "openverse", "url": "https://x/cat.jpg", "title": "Cute cat", "tags": ["cat"],
                 "width": 2000, "height": 3000, "licence": "CC0", "page": "p1", "creator": ""},
                {"provider": "openverse", "url": "https://x/cmp.jpg", "title": "Battery comparison chart",
                 "tags": ["comparison"], "width": 2000, "height": 3000, "licence": "CC0", "page": "p3",
                 "creator": ""},  # one shared word is not enough
                {"provider": "openverse", "url": "https://x/batt.jpg", "title": "Phone battery close up",
                 "tags": ["battery", "phone"], "width": 2000, "height": 3000, "licence": "CC0", "page": "p2",
                 "creator": ""}]

    class Resp:
        content = b"jpegdata"
        headers = {"content-type": "image/jpeg"}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(media, "search_openverse", fake_search)
    monkeypatch.setattr(media, "_polite", lambda *a: None)
    monkeypatch.setattr("requests.get", lambda *a, **k: Resp())
    ctx = _ctx()
    path = media.find_photo(ctx, "phone battery cold", "scene 1", tmp_path)
    assert queries == ["phone battery cold", "phone battery"]
    assert path is not None and json.loads(path.with_suffix(".json").read_text())["url"] == "https://x/batt.jpg"
    rec = ctx.decisions.records[-1]
    rejected = {o["name"] for o in rec["options"] if o["status"] == "rejected"}
    assert rec["stage"] == "media" and {"openverse: Cute cat", "openverse: Battery comparison chart"} <= rejected


def test_no_free_photo_beats_a_wrong_photo(tmp_path, monkeypatch):
    item = {"provider": "openverse", "url": "https://x/wiki.jpg", "title": "Selecting two versions for comparison",
            "tags": ["comparison"], "width": 2000, "height": 3000, "licence": "CC0", "page": "p", "creator": ""}
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: [item])
    monkeypatch.setattr(media, "_polite", lambda *a: None)
    assert media.find_photo(_ctx(), "atomic clock comparison", "scene 3", tmp_path) is None  # run 14's bad pick


def test_an_offline_photo_provider_is_skipped_instead_of_retried(tmp_path, monkeypatch):
    import requests

    calls = []

    def down(q, limit=12):
        calls.append(q)
        raise requests.ConnectionError("no network")

    down.__name__ = "search_openverse"
    monkeypatch.setattr(media, "search_openverse", down)
    monkeypatch.setattr(media, "_down", {})
    ctx = _ctx()
    assert media.find_photo(ctx, "phone battery cold", "scene 1", tmp_path) is None
    assert media.find_photo(ctx, "satellite orbit earth", "scene 2", tmp_path) is None
    assert len(calls) == 1 and not media.provider_up("search_openverse")  # one failure, then skipped
    assert any("failed to connect recently" in m for m in ctx.logs)


def test_photo_search_stops_at_the_time_budget(tmp_path, monkeypatch):
    import time as _time

    calls = []
    monkeypatch.setattr(media, "search_openverse", lambda q, limit=12: calls.append(q) or [])
    assert media.find_photo(_ctx(), "phone battery cold", "scene 1", tmp_path, deadline=_time.time() - 1) is None
    assert calls == []


def test_free_photos_need_a_free_licence_in_settings_defaults():
    s = video.media_settings({})
    assert s["free_photos"] and s["sfx"] and not s["animated_emoji"]  # CC BY assets stay off by default
    assert video.media_settings({"media": {"sfx": False}})["sfx"] is False
    q = video.photo_query("How GPS uses Einstein's relativity every day")
    assert q.count(" ") <= 2 and "uses" not in q.split() and "gps" in q.split()


def test_credit_lines_are_added_to_the_caption_once():
    meta = {"caption": "Hello", "hashtags": ["#a"], "full_caption": "Hello\n.\n.\n#a"}
    assert metadata.add_credits(meta, []) is meta
    out = metadata.add_credits(meta, [library.NOTO_CREDIT, library.NOTO_CREDIT])
    assert out["caption"].count(library.NOTO_CREDIT) == 1 and out["full_caption"].endswith("#a")


# ---------------------------------------------------------------- planner: new visual kinds

@needs_library
def test_planner_offers_a_map_for_a_named_country():
    names = video.world_map()[1]
    assert "India" in names and "United States of America" in names
    scene = {"narration": "ISRO ne India se ek naya satellite launch kiya.", "on_screen_text": "India in space"}
    cands = visuals._candidates({"topic": "ISRO launch"}, scene, scene["narration"], None, False, [],
                                {"visuals": {}}, None, {}, {"countries": names})
    m = next(c for c in cands if c["kind"] == "map")
    assert m["data"]["country"] == "India" and not visuals._validate_entry(m)
    assert visuals.find_country("Made in the USA", names) == "United States of America"
    assert visuals.find_country("Indiana Jones", names) is None


def test_source_page_is_shown_once_per_reel(tmp_path):
    shot = tmp_path / "page.jpg"
    Image.new("RGB", (1080, 2400), (240, 240, 240)).save(shot)
    page = {"src": shot.resolve().as_uri(), "url": "https://github.com/x/y", "width": 1080, "height": 2400}
    script = {"scenes": [{"narration": f"Repo feature number {k} is useful for coders.",
                          "on_screen_text": f"Feature {k} here", "visual_keyword": "x", "emoji": ""}
                         for k in range(4)]}
    plan = visuals.plan_visuals({"topic": "GitHub repo", "research": {"facts": []}}, script, {"visuals": {}},
                                [False] * 6, media={"countries": [], "source_page": page})
    shown = sum(1 for e in plan if e for k in [e["kind"]] + [a["kind"] for a in e["alternates"]]
                if k == "source_page")
    assert shown == 1


def test_headline_needs_two_words():
    assert visuals._validate_entry({"kind": "headline", "data": {"text": "Wow"}, "source": ""})
    assert not visuals._validate_entry({"kind": "headline", "data": {"text": "Wow factor"}, "source": ""})


def test_pillow_fallback_draws_the_new_kinds(tmp_path):
    shot = tmp_path / "page.jpg"
    Image.new("RGB", (1080, 2400), (30, 120, 200)).save(shot)
    colors = [(124, 58, 237), (236, 72, 153), (14, 165, 233)]
    for entry in ({"kind": "headline", "label": "h", "data": {"text": "Clocks tick faster", "keyword": "faster"}},
                  {"kind": "map", "label": "m", "data": {"country": "India", "label": "India"}},
                  {"kind": "source_page", "label": "s", "data": {"src": shot.resolve().as_uri(),
                                                                 "url": "https://github.com/x/y"}}):
        img = visuals._render_kind({**entry, "source_title": "", "fact": ""}, 540, 960, colors, (255, 214, 10), 0.5)
        assert img.size == (540, 960) and img.getbbox() is not None


# ---------------------------------------------------------------- dashboard API

def test_library_api_lists_packs_and_motion_and_serves_only_font_files():
    from fastapi import HTTPException

    from reelforge import server

    data = server.asset_library()
    assert {p["id"] for p in data["packs"]} == set(styles.PACKS) and "enter" in data["motion"]
    for bad in ("../manifest.json", "files/../../manifest.json", "..\\manifest.json", "nope.css"):
        with pytest.raises(HTTPException):
            server.library_font(bad)
    if LIB_READY:
        assert data["fonts_css"] == "/api/library/fonts/fonts.css"
        assert server.library_font("fonts.css").media_type == "text/css"


# ---------------------------------------------------------------- HTML engine with the packs

def _pack_comp(pack_id, tmp_path):
    shot = tmp_path / "page.jpg"
    if not shot.exists():
        Image.new("RGB", (1080, 2400), (240, 240, 240)).save(shot)
    theme = ["#7c3aed", "#ec4899", "#0ea5e9"]
    grad = {"type": "gradient", "colors": theme, "seed": 3}
    scenes = [
        {"kind": "hook", "start": 0, "end": 1.0, "title": "Big hook here", "emoji": "🔥", "bg": grad,
         "beats": [[0, 1.0]], "visual": None, "motion": {"enter": "slam", "transition": "cut", "emphasis": "pulse"}},
        {"kind": "scene", "start": 1.0, "end": 2.0, "title": "Clocks tick faster", "emoji": "", "bg": grad,
         "beats": [[1.0, 2.0]], "motion": {"enter": "split-chars", "transition": "whip", "emphasis": "glow"},
         "visual": {"kind": "headline", "label": "h", "source_title": "",
                    "data": {"text": "Clocks tick faster", "keyword": "faster",
                             "icon": icons.match("clock")["svg"] if icons.available() else ""}, "alts": []}},
        {"kind": "scene", "start": 2.0, "end": 3.0, "title": "Where", "emoji": "", "bg": grad,
         "beats": [[2.0, 2.5], [2.5, 3.0]], "motion": {"enter": "draw", "transition": "wipe", "emphasis": "wiggle"},
         "visual": {"kind": "map", "label": "m", "source_title": "", "data": {"country": "India", "label": "India"},
                    "alts": [{"kind": "source_page", "label": "s", "source_title": "",
                              "data": {"src": shot.resolve().as_uri(), "url": "https://github.com/x/y",
                                       "width": 1080, "height": 2400}}]}},
        {"kind": "cta", "start": 3.0, "end": 4.0, "title": "Follow karo", "emoji": "", "bg": grad,
         "beats": [[3.0, 4.0]], "motion": {"enter": "scramble", "transition": "flash", "emphasis": "highlight"},
         "visual": {"kind": "concept", "label": "c", "source_title": "",
                    "data": {"topic": "Time", "keywords": ["gravity", "satellite", "clock"]}, "alts": []}},
    ]
    comp = {"width": 270, "height": 480, "fps": 5, "duration": 4.0, "transition": 0.2,
            "theme": {"colors": theme, "accent": "#ffd60a"},
            "show": {"titles": True, "emoji": True, "progress": True, "robot": True},
            "captions": {"mode": "phrase", "spans": [[0.0, 3.8, "Ek caption yahan"]]},
            "scenes": scenes, "style": styles.style_spec(pack_id, theme, "#ffd60a")}
    if library.fonts_css_uri():
        comp["fonts_css"] = library.fonts_css_uri()
    world = video.world_map()[0]
    if world:
        comp["map"] = world
    return comp


@pytest.mark.parametrize("pack_id", list(styles.PACKS))
def test_every_pack_renders_every_new_kind_without_page_errors(pack_id, tmp_path):
    wav = _wav(tmp_path / "v.wav", 4.2)
    out = tmp_path / f"{pack_id}.mp4"
    logs = []
    stats = htmlvideo.render(_pack_comp(pack_id, tmp_path), wav=wav, out=out, total=4.0, fps=5,
                             thumb=tmp_path / "t.jpg", log=lambda m, *a: logs.append(m))
    assert stats["frames"] == 20 and out.stat().st_size > 3_000
    assert any(f"pack {pack_id}" in m for m in logs)
    if LIB_READY:
        assert not any("missing" in m for m in logs if m.startswith("HTML engine fonts")), logs


def test_light_and_dark_packs_look_different(tmp_path):
    wav = _wav(tmp_path / "v.wav", 4.2)
    means = {}
    for pid in ("neon-data", "editorial-light"):
        thumb = tmp_path / f"{pid}.jpg"
        htmlvideo.render(_pack_comp(pid, tmp_path), wav=wav, out=tmp_path / f"{pid}.mp4", total=4.0, fps=5,
                         thumb=thumb)
        means[pid] = float(np.asarray(Image.open(thumb).convert("L")).mean())
    assert means["editorial-light"] > means["neon-data"] + 60


def test_pipeline_render_applies_pack_motion_and_sound_effects(tmp_path, monkeypatch):
    wav = _wav(tmp_path / "voice.wav", 2.0, amp=0.3)
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.0, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    logs = []

    class Ctx:
        cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "html",
                         "use_stock_video": False, "crf": 30, "transition_seconds": 0},
               "design": {"style_pack": "bold-kinetic"}, "media": {"sfx": True, "sfx_volume": 0.4},
               "channel": {"language": "Hindi"}}
        workdir = tmp_path

        def step(self, *a, **k): pass
        def log(self, msg, *a, **k): logs.append(msg)
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass

    script = {"hook": "A hook.", "hook_on_screen": "HOOK", "hook_style": "question", "loop_line": "",
              "scenes": [{"narration": "One useful fact about India.", "on_screen_text": "Fact here",
                          "visual_keyword": "x", "emoji": ""}],
              "cta": "Follow.", "cta_on_screen": "FOLLOW"}
    result = video.render(Ctx(), {"topic": "Science", "research": {"facts": []}}, script, "t")
    assert result["engine"] == "html" and result["plan"]["style_pack"] == "bold-kinetic"
    comp = json.loads((tmp_path / "composition.json").read_text(encoding="utf-8"))
    assert comp["style"]["pack"] == "bold-kinetic" and all("motion" in sc for sc in comp["scenes"])
    assert comp["scenes"][0]["motion"]["transition"] == "cut"
    assert (tmp_path / "voice_sfx.wav").exists()
    assert any(m.startswith("[points] design · style pack: bold-kinetic") for m in logs)
    assert any(m.startswith("[points] audio · sound effects: voice + sound effects") for m in logs)
    assert any(m.startswith("[points] motion · scene 0 title entrance") for m in logs)

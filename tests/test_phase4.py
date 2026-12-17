"""Phase 4: script quality checks, after-effects, GPU transitions, presenter, 2.5D photos, 3D, stickers."""
import json
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from reelforge import characters, decisions, depth, factcheck, htmlvideo, library, scoring, styles, visuals
from reelforge.stages import video

HAVE_GL = bool(library.gl_transitions())
HAVE_PEEPS = bool(library.peeps())
HAVE_MODELS = bool(library.models())
HAVE_DEPTH = depth.available()
needs_extras = pytest.mark.skipif(not (HAVE_GL and HAVE_PEEPS and HAVE_MODELS and HAVE_DEPTH),
                                  reason="run: python -m reelforge.library extras")


def _ctx():
    logs = []
    return SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m),
                           logs=logs)


def _wav(path: Path, pieces: list[tuple[float, float]], sr: int = 48000) -> Path:
    """A stereo 16-bit WAV made of (seconds, amplitude) pieces of a 220 Hz tone."""
    parts = []
    for seconds, amp in pieces:
        t = np.arange(int(sr * seconds)) / sr
        parts.append(amp * np.sin(2 * np.pi * 220 * t))
    mono = (np.concatenate(parts) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(mono[:, None], 2, axis=1).tobytes())
    return path


def _frame(video_path: Path, t: float) -> np.ndarray:
    raw = subprocess.run([htmlvideo.FFMPEG, "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video_path),
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).astype(np.float32)


# ---------------------------------------------------------------- language and framing

HINGLISH = ("AI ab sirf chat nahi karega, ye aapke liye kaam bhi karega. Socho agar aapka phone khud "
            "aapki email padh ke jawab de de, toh kitna time bachega? Yahi hai agent ka kamaal.")
ENGLISH = ("Open weight models are changing everything. Developers can now run powerful systems on their "
           "own machines without paying anyone, and that is why big companies are worried about it.")


def test_hindi_share_tells_hinglish_from_english():
    assert factcheck.hindi_share([HINGLISH]) >= scoring.MIN_HINDI_SHARE
    assert factcheck.hindi_share([ENGLISH]) < scoring.MIN_HINDI_SHARE


def test_opinions_are_found_but_questions_and_quotes_are_not():
    assert factcheck.opinions_as_fact(["Open-weight AI is a Human Right"])
    assert factcheck.opinions_as_fact(["Closed AI models should be banned"])
    assert not factcheck.opinions_as_fact(["Is open-weight AI a human right?"])
    assert not factcheck.opinions_as_fact(["Experts argue that open AI is a human right"])


def _script(narration: str) -> dict:
    return {"hook": "Socho zara.", "hook_on_screen": "SOCHO", "cta": "Follow karo.", "cta_on_screen": "FOLLOW",
            "scenes": [{"narration": narration, "on_screen_text": "Fact"} for _ in range(4)]}


def test_english_draft_fails_a_blocking_check_for_a_hindi_channel():
    cfg = {"channel": {"language": "Hindi"}, "script": {"target_seconds": 50, "min_scenes": 4, "max_scenes": 8}}
    _, failed = scoring.script_checks(_script(ENGLISH), cfg)
    blocking = [f for f in failed if f.startswith(scoring.BLOCKING_CHECKS)]
    assert blocking and blocking[0].startswith(scoring.ENGLISH_FAIL)
    _, failed = scoring.script_checks(_script(HINGLISH), cfg)
    assert not any(f.startswith(scoring.ENGLISH_FAIL) for f in failed)


def test_english_is_fine_for_an_english_channel():
    cfg = {"channel": {"language": "English"}, "script": {"target_seconds": 50}}
    _, failed = scoring.script_checks(_script(ENGLISH), cfg)
    assert not any(f.startswith(scoring.ENGLISH_FAIL) for f in failed)


def test_topic_framed_as_an_opinion_loses_points():
    base = {"trend_strength": 80, "niche_fit": 80, "angle": ""}
    fact, _, _ = scoring.topic_points({**base, "topic": "Is open-weight AI a human right?"}, [])
    opinion, br, why = scoring.topic_points({**base, "topic": "Open-weight AI is a Human Right"}, [])
    assert fact - opinion == pytest.approx(scoring.OPINION_PENALTY, abs=0.2)
    assert any(b["criterion"] == "opinion stated as fact" for b in br) and "question" in why


def test_chain_title_and_recap_kinds():
    assert visuals.chain_title("Ye kaam nahi karta because rules unenforceable hain") == "WHY"
    assert visuals.chain_title("Pehle data aata hai, phir model seekhta hai") == "HOW IT WORKS"
    assert "process" not in video.RECAP_KINDS and "number_card" in video.RECAP_KINDS


# ---------------------------------------------------------------- styles: fx and GPU transitions

def test_fx_spec_follows_the_pack_and_settings():
    pack = styles.fx_spec("bold-kinetic", {})
    assert pack["grain"] > 0 and len(pack["leaks"]) == 2 and pack["vignette"] > 0
    off = styles.fx_spec("bold-kinetic", {"grain": 0, "light_leaks": False, "vignette": False})
    assert (off["grain"], off["vignette"], off["leaks"]) == (0.0, 0.0, [])
    # soft, slow grain: 1-px grain changing every 2nd frame made a 55 s reel 153 MB
    assert pack["grain"] <= 0.05 and pack["grain_px"] >= 3 and pack["grain_hold"] >= 4
    assert styles.fx_spec("bold-kinetic", {"grain": "0.2"})["grain"] == 0.2
    assert styles.fx_spec("bold-kinetic", {"grain": 9})["grain"] == 0.3          # capped
    assert styles.fx_spec("bold-kinetic", {"grain": "abc"})["grain"] == pack["grain"]  # typo: pack value
    assert styles.fx_spec("paper-tutorial", {})["leaks"] == []


def _scenes(n=6):
    return [{"i": i, "kind": "scene", "title": f"Scene {i}"} for i in range(n)]


def test_plan_motion_uses_gpu_transitions_only_when_on_and_downloaded():
    off = styles.plan_motion(_ctx(), "neon-data", _scenes(), "seed", gl_on=False)
    assert not any(m["transition"].startswith("gl:") for m in off)
    have = {"GlitchMemories", "CrossZoom"}
    on = styles.plan_motion(_ctx(), "neon-data", _scenes(), "seed", gl_on=True, gl_have=have)
    used = [m["transition"] for m in on if m["transition"].startswith("gl:")]
    assert used and all(u[3:] in have for u in used)
    missing = styles.plan_motion(_ctx(), "neon-data", _scenes(), "seed", gl_on=True, gl_have=set())
    assert not any(m["transition"].startswith("gl:") for m in missing)


def test_gl_plan_builds_windows_and_falls_back_to_crossfade():
    scenes = [{"i": 0, "start": 0.0, "end": 2.0, "motion": {"transition": "gl:CrossZoom"}},
              {"i": 1, "start": 2.0, "end": 2.4, "motion": {"transition": "gl:CrossZoom"}},
              {"i": 2, "start": 2.4, "end": 5.0, "motion": {"transition": "gl:NotDownloaded"}},
              {"i": 3, "start": 5.0, "end": 8.0, "motion": {"transition": "wipe"}}]
    gl = video._gl_plan(scenes, {"CrossZoom": {"glsl": "x"}})
    assert gl["windows"] == [[2.0, 2.4, 1, "CrossZoom"]]           # clamped to the short scene
    assert set(gl["shaders"]) == {"CrossZoom"}
    assert scenes[0]["motion"]["transition"] == "crossfade"        # the first scene has nothing before it
    assert scenes[2]["motion"]["transition"] == "crossfade"        # shader missing
    assert scenes[3]["motion"]["transition"] == "wipe"
    assert video._gl_plan([scenes[3]], {}) is None


def test_gpu_switch():
    assert "--disable-gpu" in htmlvideo.launch_args(False)
    assert "--use-angle=d3d11" in htmlvideo.launch_args(True) and "--disable-gpu" not in htmlvideo.launch_args(True)
    assert htmlvideo.wants_gpu({"webgl": True}, "auto") and not htmlvideo.wants_gpu({}, "auto")
    assert htmlvideo.wants_gpu({}, "on") and not htmlvideo.wants_gpu({"webgl": True}, "off")
    comp = {"gl": {"shaders": {"A": {}}, "windows": [[1, 1.7, 1, "A"], [3, 3.7, 2, "B"], [5, 5, 3, "A"]]}}
    assert htmlvideo.gl_windows(comp) == [[1, 1.7, 1, "A"]]


# ---------------------------------------------------------------- presenter

def test_mouth_opens_on_loud_frames_and_stays_closed_in_silence(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(1.0, 0.0), (1.0, 0.4), (1.0, 0.0)])
    mouth = characters.mouth_track(wav, 10, 3.0)
    assert len(mouth) == 30
    assert set(mouth[:10]) == {"0"} and set(mouth[20:]) == {"0"}
    assert mouth[12:18] == "111111"
    blinks = characters.blink_frames(10, 30.0, "0" * 300, seed=1)
    assert blinks and all(blinks[k + 1] == blinks[k] + 1 for k in range(0, len(blinks), 3))


def test_mouth_never_flickers_for_a_single_frame(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(0.5, 0.0), (0.1, 0.4), (0.5, 0.0)])
    mouth = characters.mouth_track(wav, 10, 1.1)
    assert "010" not in mouth and "101" not in mouth


@pytest.mark.skipif(not HAVE_PEEPS, reason="run: python -m reelforge.library extras")
def test_presenter_spec_is_the_same_person_for_the_same_topic(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(0.5, 0.0), (1.0, 0.4)])
    a = characters.presenter_spec(wav, 10, 1.5, "GPS and Einstein", "#ff5a1f")
    b = characters.presenter_spec(wav, 10, 1.5, "GPS and Einstein", "#ff5a1f")
    assert a == b and a["faces"].keys() >= {"closed", "open"} and len(a["mouth"]) == 15
    assert "#ff5a1f" in a["body"] and "__SKIN__" not in a["body"] + "".join(a["faces"].values())
    assert "CC0" in a["credit"]


def test_the_host_matches_the_voice(tmp_path):
    # Run 23: Madhur (a male voice) with a long-haired host.
    wav = _wav(tmp_path / "v.wav", [(0.5, 0.0), (1.0, 0.4)])
    topics = ["The Science of Localized Micro-climates and Urban Temperature Spikes", "GPS and Einstein",
              "Gemini Titanium", "Mumbai heat", "AI radiologists", "Smart TV privacy"]
    for t in topics:
        man = characters.presenter_spec(wav, 10, 1.5, t, "#ff5a1f", voice="hi-IN-MadhurNeural")
        woman = characters.presenter_spec(wav, 10, 1.5, t, "#ff5a1f", voice="hi-IN-SwaraNeural")
        assert man["look"]["hair"] in characters.MALE_HAIR and man["look"]["gender"] == "male"
        assert woman["look"]["hair"] in characters.FEMALE_HAIR and woman["look"]["facial_hair"] == "none"
    assert characters.voice_gender("en-IN-PrabhatNeural") == "male"
    assert characters.voice_gender("some-new-voice") is None          # unknown: any host, as before
    beards = {characters.presenter_spec(wav, 10, 1.5, t, "#ff5a1f", voice="hi-IN-MadhurNeural")["look"]["facial_hair"]
              for t in topics + ["a", "b", "c", "d", "e", "f"]}
    assert len(beards) > 1                                             # some hosts have a beard, some not


# ---------------------------------------------------------------- 2.5D, 3D, stickers

def _photo(path: Path) -> Path:
    img = Image.new("RGB", (640, 960), (90, 140, 200))
    d = ImageDraw.Draw(img)
    for x in range(0, 640, 24):                                  # texture, so movement shows in pixels
        d.line((x, 0, x + 300, 960), fill=(150, 190, 240), width=6)
    d.rectangle((0, 620, 640, 960), fill=(70, 120, 40))         # ground
    for y in range(630, 960, 22):
        d.line((0, y, 640, y), fill=(40, 80, 20), width=5)
    d.ellipse((200, 380, 440, 760), fill=(200, 60, 40))          # an object in front
    img.save(path, quality=92)
    return path


@pytest.mark.skipif(not HAVE_DEPTH, reason="run: python -m reelforge.library extras")
def test_depth_map_has_the_photo_size_and_a_0_to_1_range(tmp_path):
    photo = _photo(tmp_path / "p.jpg")
    d = depth.estimate(Image.open(photo))
    assert d.shape == (960, 640) and 0.0 <= d.min() and d.max() <= 1.0 and d.std() > 0.05
    made, spread, why = video.photo_depth(photo, tmp_path / "d.png", tmp_path)
    assert made is not None and made.exists() and spread >= video.MIN_DEPTH_SPREAD
    assert list(tmp_path.glob("depth_*.png"))   # cached for the next render


def test_photo_depth_without_the_model_keeps_the_plain_zoom(tmp_path, monkeypatch):
    monkeypatch.setattr(depth, "available", lambda: False)
    made, _, why = video.photo_depth(_photo(tmp_path / "p.jpg"), tmp_path / "d.png", None)
    assert made is None and "not downloaded" in why


@pytest.mark.skipif(not HAVE_MODELS, reason="run: python -m reelforge.library extras")
def test_model_matches_the_scene_words():
    found = visuals.match_model({"narration": "Aapka smart TV jaanta hai", "on_screen_text": ""}, library.models())
    assert found and found[1]["id"] == "Television_01"
    assert visuals.match_model({"narration": "Sabse sasta tarika", "on_screen_text": ""}, library.models()) is None


def test_stickers_match_tags_once_each():
    anims = [{"file": "rocket.json", "tags": ["rocket", "launch"], "path": "x"},
             {"file": "money.json", "tags": ["money", "paisa"], "path": "y"}]
    scenes = [{"i": 0, "kind": "hook", "narration": "rocket launch", "title": ""},
              {"i": 1, "kind": "scene", "narration": "Rocket launch hua", "title": ""},
              {"i": 2, "kind": "scene", "narration": "Phir se rocket", "title": ""},
              {"i": 3, "kind": "cta", "narration": "Paisa bachao", "title": "MONEY"}]
    got = video.pick_stickers(scenes, anims, limit=3)
    assert set(got) == {1, 3} and got[1]["file"] == "rocket.json" and got[3]["file"] == "money.json"
    assert video.pick_stickers(scenes, anims, limit=1).keys() == {1}


def test_lottie_files_need_a_licence_and_a_source(tmp_path, monkeypatch):
    folder = tmp_path / "lottie"
    folder.mkdir()
    for name in ("good.json", "nolicence.json"):
        (folder / name).write_text("{}", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps({"animations": [
        {"file": "good.json", "tags": ["a"], "license": "Lottie Simple License", "source": "https://x"},
        {"file": "nolicence.json", "tags": ["a"], "source": "https://x"},
        {"file": "missing.json", "tags": ["a"], "license": "CC0", "source": "https://x"}]}), encoding="utf-8")
    monkeypatch.setattr(library.config, "ASSETS", tmp_path)
    assert [a["file"] for a in library.lottie_animations()] == ["good.json"]


def test_library_status_reports_the_extras():
    s = library.status()
    for key in ("gl_transitions", "characters", "models", "depth", "lottie"):
        assert key in s


# ---------------------------------------------------------------- the browser draws it all

def _phase4_comp(tmp_path: Path, gpu_name: str = "CrossZoom") -> dict:
    photo = _photo(tmp_path / "bg.jpg")
    made, _, _ = video.photo_depth(photo, tmp_path / "bg_depth.png", None)
    theme = ["#7c3aed", "#ec4899", "#0ea5e9"]
    dark = {"type": "gradient", "colors": ["#101020", "#151530", "#0a0a14"], "seed": 3}
    tv = next(m for m in library.models() if m["id"] == "Television_01")
    scenes = [
        {"i": 0, "kind": "hook", "start": 0.0, "end": 1.0, "title": "TV dekh raha hai", "emoji": "", "bg": dark,
         "beats": [[0.0, 1.0]], "visual": None, "motion": {"enter": "slam", "transition": "cut", "emphasis": "pulse"}},
        {"i": 1, "kind": "scene", "start": 1.0, "end": 2.2, "title": "Photo", "emoji": "",
         "bg": {"type": "photo", "src": photo.as_uri(), "depth": made.as_uri(), "zoom_in": True, "dx": 0.6, "dy": 0.3},
         "beats": [[1.0, 2.2]], "visual": None,
         "motion": {"enter": "pop", "transition": "gl:" + gpu_name, "emphasis": "glow"}},
        {"i": 2, "kind": "scene", "start": 2.2, "end": 3.4, "title": "", "emoji": "", "bg": dark,
         "beats": [[2.2, 3.4]], "motion": {"enter": "pop", "transition": "crossfade", "emphasis": "glow"},
         "visual": {"kind": "model3d", "label": "3D", "source_title": "", "alts": [],
                    "data": {"url": Path(tv["path"]).resolve().as_uri(), "model": tv["id"], "label": "Smart TV",
                             "chip": "IN 3D"}}},
    ]
    comp = {"width": 270, "height": 480, "fps": 10, "duration": 3.4, "transition": 0.2,
            "theme": {"colors": theme, "accent": "#ffd60a"},
            "show": {"titles": True, "emoji": True, "progress": True, "robot": True},
            "captions": {"mode": "phrase", "spans": [[0.0, 3.3, "Ek caption yahan"]]},
            "scenes": scenes, "style": styles.style_spec("bold-kinetic", theme, "#ffd60a")}
    comp["style"]["fx"] = styles.fx_spec("bold-kinetic", {})
    comp["gl"] = video._gl_plan(scenes, library.gl_transitions())
    wav = _wav(tmp_path / "voice.wav", [(0.3, 0.0), (3.2, 0.35)])
    comp["presenter"] = characters.presenter_spec(wav, 10, 3.4, "TV", "#ff5a1f")
    comp["webgl"] = True
    return comp


@needs_extras
@pytest.mark.parametrize("gpu", ["off", "auto"])
def test_gpu_transition_depth_photo_3d_and_presenter_render_without_errors(tmp_path, gpu):
    comp = _phase4_comp(tmp_path)
    out, logs = tmp_path / "o.mp4", []
    stats = htmlvideo.render(comp, wav=tmp_path / "voice.wav", out=out, total=3.4, fps=10, gpu=gpu,
                             log=lambda m, *a: logs.append(m))
    assert stats["frames"] == 34 and stats["gl_transitions"] == 1
    if gpu == "off":
        assert stats["gpu"] is False     # 'auto' may use the chip or fall back to software
    assert any(m.startswith("HTML engine WebGL: ") and "unavailable" not in m for m in logs), logs
    assert any("3D models loaded: 1" in m for m in logs), logs
    assert not any("could not be drawn" in m or "failed" in m for m in logs if "console" in m), logs
    before, during, after = _frame(out, 0.9), _frame(out, 1.35), _frame(out, 2.0)
    # Mid-transition is a blend of two different scenes: it matches neither of them.
    assert np.abs(during - before).mean() > 4 and np.abs(during - after).mean() > 4
    # The 3D card turns: two frames of the model scene differ.
    assert np.abs(_frame(out, 2.7) - _frame(out, 3.2)).mean() > 0.3


@needs_extras
def test_depth_photo_moves_between_frames(tmp_path):
    comp = _phase4_comp(tmp_path)
    comp["gl"], comp["scenes"][1]["motion"]["transition"] = None, "cut"
    comp["presenter"], comp["captions"] = None, {"mode": "off"}
    comp["style"]["fx"] = {"grain": 0, "vignette": 0, "leaks": []}
    comp["show"]["titles"] = False
    out = tmp_path / "d.mp4"
    htmlvideo.render(comp, wav=tmp_path / "voice.wav", out=out, total=3.4, fps=10, gpu="off")
    assert np.abs(_frame(out, 1.1) - _frame(out, 2.1)).mean() > 1.0


RED_SQUARE = {  # the smallest useful Lottie: a red square that turns once a second
    "v": "5.7.4", "fr": 30, "ip": 0, "op": 30, "w": 100, "h": 100, "nm": "square", "ddd": 0, "assets": [],
    "layers": [{"ddd": 0, "ind": 1, "ty": 4, "nm": "sq", "sr": 1, "ao": 0, "ip": 0, "op": 30, "st": 0, "bm": 0,
                "ks": {"o": {"a": 0, "k": 100}, "p": {"a": 0, "k": [50, 50, 0]}, "a": {"a": 0, "k": [0, 0, 0]},
                       "s": {"a": 0, "k": [100, 100, 100]},
                       "r": {"a": 1, "k": [{"t": 0, "s": [0], "i": {"x": [0.5], "y": [0.5]}, "o": {"x": [0.5], "y": [0.5]}},
                                           {"t": 30, "s": [90]}]}},
                "shapes": [{"ty": "gr", "it": [
                    {"ty": "rc", "d": 1, "s": {"a": 0, "k": [70, 70]}, "p": {"a": 0, "k": [0, 0]}, "r": {"a": 0, "k": 0}},
                    {"ty": "fl", "c": {"a": 0, "k": [1, 0, 0, 1]}, "o": {"a": 0, "k": 100}, "r": 1},
                    {"ty": "tr", "p": {"a": 0, "k": [0, 0]}, "a": {"a": 0, "k": [0, 0]}, "s": {"a": 0, "k": [100, 100]},
                     "r": {"a": 0, "k": 0}, "o": {"a": 0, "k": 100}}]}]}]}


def test_lottie_sticker_is_drawn_top_right(tmp_path):
    grad = {"type": "gradient", "colors": ["#101020", "#151530", "#0a0a14"], "seed": 3}
    scenes = [{"i": 0, "kind": "scene", "start": 0.0, "end": 2.0, "title": "", "emoji": "", "bg": grad,
               "beats": [[0.0, 2.0]], "visual": None, "sticker": RED_SQUARE,
               "motion": {"enter": "pop", "transition": "cut", "emphasis": "pulse"}}]
    theme = ["#101020", "#151530", "#0a0a14"]
    comp = {"width": 270, "height": 480, "fps": 10, "duration": 2.0, "transition": 0.2,
            "theme": {"colors": theme, "accent": "#ffd60a"},
            "show": {"titles": False, "emoji": False, "progress": False, "robot": False},
            "captions": {"mode": "off"}, "scenes": scenes, "style": styles.style_spec("neon-data", theme, "#ffd60a")}
    comp["style"]["fx"] = {"grain": 0, "vignette": 0, "leaks": []}
    out = tmp_path / "s.mp4"
    htmlvideo.render(comp, wav=_wav(tmp_path / "v.wav", [(2.0, 0.0)]), out=out, total=2.0, fps=10)
    raw = subprocess.run([htmlvideo.FFMPEG, "-loglevel", "error", "-ss", "1.5", "-i", str(out), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    rgb = np.frombuffer(raw, dtype=np.uint8).reshape(480, 270, 3).astype(int)
    box = rgb[70:115, 205:250]             # .sticker: right 50, top 250, 230 px (1080 layout) = x 200-257, y 62-120
    red = (box[..., 0] > 150) & (box[..., 1] < 90) & (box[..., 2] < 90)
    assert red.mean() > 0.2, red.mean()
    assert not ((rgb[300:400, 20:120, 0] > 150) & (rgb[300:400, 20:120, 1] < 90)).any()  # nowhere else


# ---------------------------------------------------------------- the whole video stage

@needs_extras
def test_pipeline_adds_presenter_fx_and_logs_every_choice(tmp_path, monkeypatch):
    wav = _wav(tmp_path / "voice.wav", [(0.3, 0.0), (2.0, 0.35)])
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.3, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    logs = []

    class Ctx:
        cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "html",
                         "use_stock_video": False, "crf": 30, "transition_seconds": 0, "gpu": "off"},
               "design": {"style_pack": "bold-kinetic"}, "media": {"sfx": False, "free_photos": False,
                                                                   "source_page": False},
               "channel": {"language": "Hindi"}}
        workdir = tmp_path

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
    comp = json.loads((tmp_path / "composition.json").read_text(encoding="utf-8"))
    assert comp["presenter"]["mouth"].count("1") > 0 and comp["style"]["fx"]["grain"] > 0
    effects = result["plan"]["effects"]
    assert effects["presenter"] and effects["gpu"] is False
    for subject in ("after-effects", "GPU transitions", "presenter", "graphics chip"):
        assert any(m.startswith(f"[points] ") and f"· {subject}:" in m for m in logs), subject


def test_pipeline_respects_the_design_switches(tmp_path, monkeypatch):
    wav = _wav(tmp_path / "voice.wav", [(0.3, 0.0), (2.0, 0.35)])
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.3, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)

    class Ctx:
        cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "html",
                         "use_stock_video": False, "crf": 30, "transition_seconds": 0},
               "design": {"style_pack": "bold-kinetic", "gpu_transitions": False, "presenter": False,
                          "models_3d": False, "grain": 0, "light_leaks": False, "vignette": False},
               "media": {"sfx": False, "free_photos": False, "source_page": False, "depth_photos": False},
               "channel": {"language": "Hindi"}}
        workdir = tmp_path

        def step(self, *a, **k): pass
        def log(self, msg, *a, **k): pass
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass

    script = {"hook": "Aapka TV.", "hook_on_screen": "TV", "hook_style": "question", "loop_line": "",
              "scenes": [{"narration": "Aapka smart TV sab jaanta hai yaar.", "on_screen_text": "Smart TV",
                          "visual_keyword": "tv", "emoji": ""}],
              "cta": "Follow karo.", "cta_on_screen": "FOLLOW"}
    video.render(Ctx(), {"topic": "Smart TV", "research": {"facts": []}}, script, "t")
    comp = json.loads((tmp_path / "composition.json").read_text(encoding="utf-8"))
    assert "presenter" not in comp and "gl" not in comp and "webgl" not in comp
    fx = comp["style"]["fx"]
    assert (fx["grain"], fx["vignette"], fx["leaks"]) == (0.0, 0.0, [])
    assert not any((sc.get("visual") or {}).get("kind") == "model3d" for sc in comp["scenes"])

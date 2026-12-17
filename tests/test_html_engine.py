"""Phase 2: the HTML render engine (Playwright + Chromium + GSAP)."""
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
import pytest
from PIL import Image

from reelforge import htmlvideo
from reelforge.stages import video


def _silence(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x00\x00\x00\x00" * int(48000 * seconds))
    return path


def _comp(**over):
    base = {
        "width": 270, "height": 480, "fps": 10, "duration": 3.0, "transition": 0.2,
        "theme": {"colors": ["#7c3aed", "#ec4899", "#0ea5e9"], "accent": "#ffd60a"},
        "show": {"titles": True, "emoji": True, "progress": True, "robot": True},
        "captions": {"mode": "phrase", "spans": [[0.0, 1.4, "First caption"], [1.5, 2.9, "Second caption"]]},
        "scenes": [
            {"kind": "hook", "start": 0, "end": 1.5, "title": "Big hook", "emoji": "",
             "bg": {"type": "gradient", "colors": ["#7c3aed", "#ec4899", "#0ea5e9"], "seed": 3},
             "beats": [[0, 1.5]], "visual": None},
            {"kind": "scene", "start": 1.5, "end": 3.0, "title": "A number", "emoji": "",
             "bg": {"type": "gradient", "colors": ["#0ea5e9", "#7c3aed", "#ec4899"], "seed": 9},
             "beats": [[1.5, 2.3], [2.3, 3.0]],
             "visual": {"kind": "number_card", "label": "Key number", "source_title": "Test",
                        "data": {"value": "17,458", "unit": "", "currency": "", "label": "keystrokes"},
                        "alts": [{"kind": "concept", "label": "c", "source_title": "",
                                  "data": {"topic": "Keys", "keywords": ["vibration"]}}]}},
        ],
    }
    base.update(over)
    return base


def _frame(video_path: Path, t: float, out: Path) -> Image.Image:
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", str(t), "-i",
                    str(video_path), "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")


def test_engine_is_available_with_bundled_templates():
    ok, why = htmlvideo.available()
    assert ok, why
    assert (htmlvideo.TEMPLATES / "vendor" / "gsap.min.js").stat().st_size > 50_000


def test_html_render_makes_a_deterministic_video(tmp_path):
    wav = _silence(tmp_path / "v.wav", 3.2)
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    stats = htmlvideo.render(_comp(), wav=wav, out=a, total=3.0, fps=10, thumb=tmp_path / "t.jpg")
    htmlvideo.render(_comp(), wav=wav, out=b, total=3.0, fps=10)
    assert stats["frames"] == 30 and a.stat().st_size > 5_000 and (tmp_path / "t.jpg").exists()
    fa, fb = _frame(a, 2.0, tmp_path / "fa.png"), _frame(b, 2.0, tmp_path / "fb.png")
    assert fa.size == (270, 480)
    diff = sum(abs(x - y) for x, y in zip(fa.tobytes(), fb.tobytes())) / len(fa.tobytes())
    assert diff < 2.0  # same composition, same frame (only encoder noise)


def test_number_card_counts_up_to_the_sourced_value(tmp_path):
    wav = _silence(tmp_path / "v.wav", 3.2)
    out = tmp_path / "n.mp4"
    htmlvideo.render(_comp(width=540, height=960), wav=wav, out=out, total=3.0, fps=10)
    late = _frame(out, 2.2, tmp_path / "late.png")  # count-up finished, still on beat 1
    early = _frame(out, 1.0, tmp_path / "early.png")  # hook card, no panel yet
    assert sum(late.getpixel((270, 470))) != sum(early.getpixel((270, 470)))


def test_template_errors_raise_so_the_pipeline_can_fall_back(tmp_path):
    wav = _silence(tmp_path / "v.wav", 1.2)
    broken = _comp(scenes="not a list")
    with pytest.raises(Exception):
        htmlvideo.render(broken, wav=wav, out=tmp_path / "x.mp4", total=1.0, fps=5)


def _ctx(tmp_path, logs, **video_cfg):
    class Ctx:
        cfg = {"video": {"width": 270, "height": 480, "fps": 5, "voice": "t", "engine": "html",
                         "use_stock_video": False, "crf": 30, "transition_seconds": 0, **video_cfg}}
        workdir = tmp_path
        def step(self, *a, **k): pass
        def log(self, msg, *a, **k): logs.append(msg)
        def progress(self, *a, **k): pass
        def preview(self): pass
        def partial(self, *a, **k): pass
    return Ctx()


SCRIPT = {"hook": "A hook.", "hook_on_screen": "HOOK", "hook_style": "question", "loop_line": "",
          "scenes": [{"narration": "One useful fact.", "on_screen_text": "Fact", "visual_keyword": "x", "emoji": ""}],
          "cta": "Follow.", "cta_on_screen": "FOLLOW"}


def test_pipeline_render_uses_the_html_engine(tmp_path, monkeypatch):
    wav = _silence(tmp_path / "voice.wav", 2.0)
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.0, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)
    logs = []
    result = video.render(_ctx(tmp_path, logs), {"topic": "Science", "research": {"facts": []}}, SCRIPT, "t")
    assert result["engine"] == "html" and Path(result["video_path"]).exists()
    comp = (tmp_path / "composition.json").read_text(encoding="utf-8")
    assert '"kind": "hook"' in comp and '"mode": "phrase"' in comp
    assert any(m.startswith("[points] video · render engine: html") for m in logs)


def test_render_falls_back_to_pillow_when_the_browser_fails(tmp_path, monkeypatch):
    wav = _silence(tmp_path / "voice.wav", 2.0)
    monkeypatch.setattr(video, "synthesize", lambda ctx, text, wd: (wav, 2.0, []))
    monkeypatch.setattr(video, "fetch_pexels_video", lambda *a: None)
    monkeypatch.setattr(video, "fetch_pexels", lambda *a: None)

    def boom(*a, **k):
        raise htmlvideo.HTMLRenderError("browser crashed")

    monkeypatch.setattr(video.htmlvideo, "render", boom)
    logs = []
    result = video.render(_ctx(tmp_path, logs), {"topic": "Science", "research": {"facts": []}}, SCRIPT, "t")
    assert result["engine"] == "pillow" and Path(result["video_path"]).exists()
    assert any("HTML engine failed" in m for m in logs)
    assert any("render engine (retry)" in m and "pillow" in m for m in logs)

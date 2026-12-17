"""Stage 4 — 1080x1920 @ 60 fps reel renderer.

Pipeline:  narration -> neural TTS (edge-tts, word timings) -> per-scene backgrounds
(Pexels stock photos with Ken-Burns motion, or procedural animated gradients) ->
frame-by-frame compositing in Pillow (hook card, scene titles, karaoke captions with
word pop, progress bar) -> raw frames piped straight into ffmpeg (H.264, 60 fps, AAC).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import random
import re
import subprocess
import time
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .. import characters, config, decisions, depth, factcheck, htmlvideo, library, loudness, qa, scoring, sound, styles
from .. import icons as icon_lib
from .. import media as media_lib
from .. import visuals as visual_engine
from . import director as director_stage
from .script import full_narration, is_open_ended

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
logging.getLogger("imageio_ffmpeg").setLevel(logging.ERROR)

THEMES = {
    "neon":   [(124, 58, 237), (236, 72, 153), (14, 165, 233)],
    "sunset": [(251, 113, 133), (249, 115, 22), (139, 92, 246)],
    "ocean":  [(6, 182, 212), (37, 99, 235), (16, 185, 129)],
    "forest": [(34, 197, 94), (20, 83, 45), (234, 179, 8)],
    "mono":   [(80, 80, 90), (30, 30, 40), (160, 160, 170)],
}
ACCENT = (255, 214, 10)

FONT_CANDIDATES = ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf",
                   "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
BLACK_CANDIDATES = ["C:/Windows/Fonts/seguibl.ttf", "C:/Windows/Fonts/ariblk.ttf"] + FONT_CANDIDATES
EMOJI_FONT = "C:/Windows/Fonts/seguiemj.ttf"

_font_cache: dict = {}
_black_override: list[str] = []   # set by choose_font() for the current render

# Caption/title font candidates the renderer compares (name, file, css family/weight for the Studio)
FONT_OPTIONS = [
    {"name": "Segoe UI Black", "path": "C:/Windows/Fonts/seguibl.ttf", "css": "'Segoe UI Black','Segoe UI'", "weight": 900, "heft": 1.0},
    {"name": "Arial Black", "path": "C:/Windows/Fonts/ariblk.ttf", "css": "'Arial Black'", "weight": 900, "heft": 0.95},
    {"name": "Impact", "path": "C:/Windows/Fonts/impact.ttf", "css": "Impact", "weight": 400, "heft": 0.9},
    {"name": "Segoe UI Bold", "path": "C:/Windows/Fonts/segoeuib.ttf", "css": "'Segoe UI'", "weight": 700, "heft": 0.78},
    {"name": "Arial Bold", "path": "C:/Windows/Fonts/arialbd.ttf", "css": "Arial", "weight": 700, "heft": 0.72},
]


def font(size: int, black=False) -> ImageFont.FreeTypeFont:
    key = (size, black, tuple(_black_override))
    if key not in _font_cache:
        for p in ((_black_override + BLACK_CANDIDATES) if black else FONT_CANDIDATES):
            if Path(p).exists():
                _font_cache[key] = ImageFont.truetype(p, size)
                break
        else:
            _font_cache[key] = ImageFont.load_default(size)
    return _font_cache[key]


# ---------------------------------------------------------------- audio / TTS

def _norm(w: str) -> str:
    return re.sub(r"[^\w]", "", w.lower())


async def _edge_tts(text: str, voice: str, rate: str, pitch: str, mp3: Path) -> list[dict]:
    import edge_tts

    try:
        com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    except TypeError:  # older edge-tts versions
        try:
            com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        except TypeError:
            com = edge_tts.Communicate(text, voice, rate=rate)
    marks = []
    with open(mp3, "wb") as f:
        async for chunk in com.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                marks.append({"text": chunk["text"], "start": chunk["offset"] / 1e7,
                              "end": (chunk["offset"] + chunk["duration"]) / 1e7})
    return marks


def _sapi_tts(text: str, wav: Path):
    import pyttsx3

    eng = pyttsx3.init()
    eng.setProperty("rate", 185)
    eng.save_to_file(text, str(wav))
    eng.runAndWait()


def _wav_duration(wav: Path) -> float:
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


TTS_RETRY_WAITS = (0, 3, 8)  # seconds before each Edge TTS attempt


def synthesize(ctx, text: str, workdir: Path) -> tuple[Path, float, list[dict]]:
    vcfg = ctx.cfg["video"]
    mp3, wav = workdir / "voice.mp3", workdir / "voice.wav"
    marks: list[dict] = []
    errors = []
    # Edge TTS sometimes drops the connection (run 25: ConnectionClosedBeforeAudio) and the reel
    # got the robotic Windows voice reading Hinglish. A retry almost always works.
    for attempt, wait in enumerate(TTS_RETRY_WAITS):
        if wait:
            time.sleep(wait)
        try:
            marks = asyncio.run(_edge_tts(text, vcfg["voice"], vcfg.get("voice_rate", "+0%"),
                                          vcfg.get("voice_pitch", "+0Hz"), mp3))
            if not mp3.exists() or mp3.stat().st_size < 1000:
                raise RuntimeError("no audio received")
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(mp3), "-ar", "48000", "-ac", "2",
                            str(wav)], check=True)
            ctx.voice_engine = "edge"
            ctx.log(f"Neural voice: {vcfg['voice']} ({len(marks)} word timings)"
                    + (f" after {attempt} retry(s)" if attempt else ""))
            return wav, _wav_duration(wav), marks
        except Exception as e:
            errors.append(type(e).__name__)
            if attempt < len(TTS_RETRY_WAITS) - 1:
                ctx.log(f"edge-tts failed ({type(e).__name__}); trying again in "
                        f"{TTS_RETRY_WAITS[attempt + 1]:g}s", "warn")
    ctx.voice_engine = "sapi"
    ctx.log(f"edge-tts unavailable after {len(errors)} tries ({', '.join(errors)}); falling back to "
            "Windows SAPI voice (check the reel before approving)", "warn")
    raw = workdir / "voice_raw.wav"
    _sapi_tts(text, raw)
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(raw), "-ar", "48000", "-ac", "2", str(wav)],
                   check=True)
    return wav, _wav_duration(wav), []


SILENCE_RMS = 0.01  # ~ -40 dBFS: below this a stretch of the voice track counts as silent


def tighten_pauses(wav: Path, marks: list[dict], max_pause: float) -> tuple[float, list[dict], float]:
    """Shorten silent gaps between words to ``max_pause`` seconds, in place.

    Gaps come from the TTS word timings. A gap is only cut when the audio inside it is
    really silent, so wrong timings can never cut speech. Word timings are shifted to
    match the shorter audio. Returns ``(new_duration, new_marks, seconds_removed)``.
    """
    if max_pause <= 0 or len(marks) < 2:
        return _wav_duration(wav), marks, 0.0
    with wave.open(str(wav)) as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        return _wav_duration(wav), marks, 0.0
    sr, channels = params.framerate, params.nchannels
    audio = np.frombuffer(raw, dtype=np.int16).reshape(-1, channels)
    keep_each = max_pause / 2
    cuts: list[tuple[int, int]] = []
    for prev, nxt in zip(marks, marks[1:]):
        gap = nxt["start"] - prev["end"]
        if gap <= max_pause + 0.05:
            continue
        a = int((prev["end"] + keep_each) * sr)
        b = min(int((nxt["start"] - keep_each) * sr), len(audio))
        if b - a < int(0.05 * sr):
            continue
        segment = audio[a:b].astype(np.float32) / 32768.0
        if float(np.sqrt(np.mean(segment ** 2))) > SILENCE_RMS:
            continue  # not silent: the timings are off here, leave it alone
        cuts.append((a, b))
    if not cuts:
        return _wav_duration(wav), marks, 0.0
    pieces, pos = [], 0
    for a, b in cuts:
        pieces.append(audio[pos:a])
        pos = b
    pieces.append(audio[pos:])
    tightened = np.concatenate(pieces)
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(tightened.tobytes())

    def removed_before(t: float) -> float:
        return sum((b - a) / sr for a, b in cuts if b / sr <= t + 1e-6)

    shifted = [{**m, "start": m["start"] - removed_before(m["start"]),
                "end": m["end"] - removed_before(m["end"])} for m in marks]
    removed = sum(b - a for a, b in cuts) / sr
    return len(tightened) / sr, shifted, removed


def last_sound(wav: Path, window: float = 0.05) -> float:
    """Time (s) at which the last non-silent 50 ms window of the voice track ends."""
    try:
        with wave.open(str(wav)) as w:
            sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
    except (OSError, wave.Error, EOFError):
        return 0.0
    if width != 2 or not raw:
        return 0.0
    audio = np.frombuffer(raw, dtype=np.int16).reshape(-1, ch).astype(np.float32).mean(axis=1) / 32768.0
    n = max(1, int(window * sr))
    usable = len(audio) // n * n
    if usable == 0:
        return 0.0
    rms = np.sqrt(np.mean(audio[:usable].reshape(-1, n) ** 2, axis=1))
    loud = np.nonzero(rms > SILENCE_RMS)[0]
    return float((loud[-1] + 1) * n / sr) if len(loud) else 0.0


def plan_beats(scene_t: list[tuple[float, float]], bounds: list[tuple[int, int]],
               words: list[str], times: list[tuple[float, float]],
               max_beat: float) -> list[list[tuple[float, float]]]:
    """Split each scene window into beats no longer than ~``max_beat`` seconds.

    Cuts land on a word start, preferring the word after a comma or full stop, so the
    picture changes with the sentence rather than mid-word.
    """
    beats = []
    for si, (a, b) in enumerate(scene_t):
        if max_beat <= 0 or b - a <= max_beat + 0.5:
            beats.append([(a, b)])
            continue
        n = max(1, math.ceil((b - a - 0.5) / max_beat))
        lo, hi = bounds[si] if si < len(bounds) else (0, 0)
        starts = [(times[w][0], words[w - 1][-1:] in ",.;:!?—" if w > 0 else False)
                  for w in range(lo + 1, min(hi, len(times)))]
        cuts, last = [], a
        for k in range(1, n):
            target = a + k * (b - a) / n
            options = [(abs(t - target) - (0.35 if punct else 0), t) for t, punct in starts
                       if last + 1.0 <= t <= b - 1.0]
            if options:
                cut = min(options)[1]
            else:
                cut = target
            if cut - last >= 1.0 and b - cut >= 1.0:
                cuts.append(cut)
                last = cut
        edges = [a] + cuts + [b]
        beats.append([(edges[k], edges[k + 1]) for k in range(len(edges) - 1)])
    return beats


def align_words(words: list[str], marks: list[dict], duration: float) -> list[tuple[float, float]]:
    """Map each script word to (start, end) seconds using TTS word boundaries when present.

    The voice's word list is not the script's: "v2.6.0" comes back as five marks ('v2', '.',
    '6', '.', '0'), "40%" may be two. Run 26 matched each word within the next 4 marks, lost
    its place after "v2.6.0", and every later scene started too early (the CTA at 16 s of a
    49 s reel). Now both lists are aligned as sequences (difflib): equal words are anchors,
    and the words between two anchors share the time of the marks between them.
    """
    import difflib

    times: list[tuple[float, float] | None] = [None] * len(words)
    a = [_norm(w) for w in words]
    b = [_norm(m["text"]) for m in marks]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                times[i1 + k] = (marks[j1 + k]["start"], marks[j1 + k]["end"])
        elif tag == "replace" and i2 > i1:
            # The voice said these words differently ("v2.6.0" -> v2 . 6 . 0): share the marks' span.
            t0, t1 = marks[j1]["start"], max(marks[j2 - 1]["end"], marks[j1]["start"] + 0.05)
            weights = [len(w) + 1 for w in words[i1:i2]]
            total, t = sum(weights), t0
            for k, wgt in enumerate(weights):
                d = (t1 - t0) * wgt / total
                times[i1 + k] = (t, t + d)
                t += d
    # Fill gaps: proportional by character length between known anchors
    if not any(times):
        total = sum(len(w) + 1 for w in words)
        t, out = 0.0, []
        for w in words:
            d = duration * (len(w) + 1) / total
            out.append((t, t + d))
            t += d
        return out
    for i in range(len(words)):
        if times[i] is None:
            prev_end = next((times[k][1] for k in range(i - 1, -1, -1) if times[k]), 0.0)
            nxt = next((times[k][0] for k in range(i + 1, len(words)) if times[k]), duration)
            gap_words = [k for k in range(i, len(words)) if times[k] is None]
            run_len = 1
            for k in gap_words[1:]:
                if k == gap_words[0] + run_len:
                    run_len += 1
            step = max((nxt - prev_end) / run_len, 0.05)
            times[i] = (prev_end, prev_end + step)
    return times  # type: ignore[return-value]


# ---------------------------------------------------------------- backgrounds

def fetch_pexels(keyword: str, cache: Path) -> Image.Image | None:
    key = config.env("PEXELS_API_KEY")
    if not key:
        return None
    fname = cache / (hashlib.md5(keyword.encode()).hexdigest() + ".jpg")
    try:
        if not fname.exists():
            r = requests.get("https://api.pexels.com/v1/search",
                             params={"query": keyword, "orientation": "portrait", "per_page": 5},
                             headers={"Authorization": key}, timeout=15)
            r.raise_for_status()
            photos = r.json().get("photos", [])
            if not photos:
                return None
            url = random.choice(photos)["src"]["large2x"]
            fname.write_bytes(requests.get(url, timeout=30).content)
        return Image.open(fname).convert("RGB")
    except Exception:
        return None


def fetch_pexels_video(keyword: str, cache: Path, W: int, H: int) -> tuple[Path, dict] | None:
    """Download a portrait stock clip for a scene; returns (path, attribution)."""
    key = config.env("PEXELS_API_KEY")
    if not key:
        return None
    fname = cache / (hashlib.md5(("video:" + keyword).encode()).hexdigest() + ".mp4")
    meta = {"keyword": keyword, "source": "pexels"}
    if fname.exists():
        return fname, meta
    try:
        r = requests.get("https://api.pexels.com/videos/search",
                         params={"query": keyword, "orientation": "portrait", "per_page": 5},
                         headers={"Authorization": key}, timeout=15)
        r.raise_for_status()
        videos = r.json().get("videos", [])
        for video in videos:
            files = [f for f in video.get("video_files", []) if f.get("link")]
            if not files:
                continue
            files.sort(key=lambda f: abs((f.get("height") or H) - H))
            chosen = files[0]
            data = requests.get(chosen["link"], timeout=60)
            data.raise_for_status()
            fname.write_bytes(data.content)
            meta.update({"pexels_url": video.get("url", ""),
                         "author": (video.get("user") or {}).get("name", "")})
            return fname, meta
    except Exception:
        return None
    return None


class PhotoBG:
    """Ken-Burns zoom + pan over a still photo."""

    def __init__(self, img: Image.Image, W: int, H: int, seed: int):
        scale = max(W * 1.18 / img.width, H * 1.18 / img.height)
        self.img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
        self.img = Image.eval(self.img, lambda v: int(v * 0.72))  # darken for text legibility
        self.W, self.H = W, H
        rnd = random.Random(seed)
        self.zoom_in = rnd.random() > 0.5
        self.dx, self.dy = rnd.uniform(-1, 1), rnd.uniform(-1, 1)

    def frame(self, p: float) -> Image.Image:
        z = 1.0 + 0.15 * (p if self.zoom_in else 1 - p)
        cw, ch = self.img.width / z, self.img.height / z
        cw, ch = max(cw, self.W * 1.0), max(ch, self.H * 1.0)
        mx, my = (self.img.width - cw) / 2, (self.img.height - ch) / 2
        x0 = mx + self.dx * mx * (p - 0.5)
        y0 = my + self.dy * my * (p - 0.5)
        return self.img.resize((self.W, self.H), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))


class VideoBG:
    """Stream a stock video clip as a scene background, looped to the scene length."""

    def __init__(self, path: Path, W: int, H: int, fps: int, scene_duration: float):
        self.path, self.W, self.H, self.FPS = path, W, H, fps
        self.scene_duration = max(scene_duration, 0.1)
        self.reader = None
        self.meta = None
        self.idx = -1
        self.last = None

    def _open(self):
        if self.reader is not None:
            try:
                self.reader.close()
            except Exception:
                pass
        self.reader = imageio_ffmpeg.read_frames(
            str(self.path), pix_fmt="rgb24",
            output_params=["-vf", f"scale={self.W}:{self.H}:force_original_aspect_ratio=increase,"
                                  f"crop={self.W}:{self.H}", "-r", str(self.FPS)])
        self.meta = next(self.reader)
        self.idx = -1
        self.last = None

    def frame(self, p: float) -> Image.Image:
        if self.reader is None:
            self._open()
        duration = float(self.meta.get("duration") or 0)
        total = max(1, int(duration * self.FPS))
        target = total - 1 if p >= 1 else int(p * self.scene_duration * self.FPS) % total
        if target < self.idx:
            self._open()
        while self.idx < target:
            try:
                data = next(self.reader)
            except StopIteration:
                self._open()
                continue
            size = self.meta.get("size") or (self.W, self.H)
            img = Image.frombytes("RGB", (size[0], size[1]), data)
            self.last = img.resize((self.W, self.H), Image.BILINEAR) if img.size != (self.W, self.H) else img
            self.idx += 1
        return self.last or Image.new("RGB", (self.W, self.H), (20, 20, 30))

    def close(self):
        if self.reader is not None:
            try:
                self.reader.close()
            except Exception:
                pass
            self.reader = None


class GradientBG:
    """Procedural animated plasma gradient (no assets needed)."""

    LW, LH = 108, 192

    def __init__(self, colors, W, H, seed):
        self.W, self.H = W, H
        self.seed = seed
        self.c = np.array(colors, dtype=np.float32)
        rnd = np.random.default_rng(seed)
        self.ph = rnd.uniform(0, 6.28, size=6)
        y, x = np.mgrid[0:self.LH, 0:self.LW].astype(np.float32)
        self.x, self.y = x / self.LW, y / self.LH

    def frame(self, t: float) -> Image.Image:
        x, y, ph = self.x, self.y, self.ph
        a = 0.5 + 0.5 * np.sin(3.0 * x + 1.7 * t * 0.6 + ph[0]) * np.cos(2.0 * y - t * 0.4 + ph[1])
        b = 0.5 + 0.5 * np.sin(2.5 * y + t * 0.5 + ph[2] + 2.0 * np.sin(x * 3 + t * 0.3))
        c = 0.5 + 0.5 * np.cos(4.0 * np.hypot(x - 0.5 - 0.2 * math.sin(t * 0.5), y - 0.5) - t * 0.8 + ph[3])
        w = np.stack([a, b, c], -1) + 0.2   # epsilon keeps the mix stable (no blown-out primaries)
        w = w / w.sum(-1, keepdims=True)
        rgb = (w @ self.c) * (0.55 + 0.25 * c[..., None])
        # Soft drifting bokeh orbs for depth
        for i in range(6):
            ox = 0.5 + 0.42 * math.sin(t * (0.13 + i * 0.03) + ph[i] * 3)
            oy = (1.1 - ((t * (0.025 + i * 0.006) + ph[i] / 6.28) % 1.25))
            d2 = ((x - ox) * 0.5625) ** 2 + (y - oy) ** 2
            rgb += (np.exp(-d2 / (0.0012 + 0.0009 * (i % 3))) * 70)[..., None]
        img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))
        return img.resize((self.W, self.H), Image.BILINEAR)


# ---------------------------------------------------------------- text helpers

def draw_text_center(img: Image.Image, text: str, cy: int, size: int, fill=(255, 255, 255),
                     max_w: int = 940, black=True, stroke=10, scale=1.0, alpha=1.0):
    """Word-wrapped, stroked, centered text. Draws on a layer so scale/alpha animate.

    ``size``, ``max_w`` and ``stroke`` are given for a 1080 px wide frame and scaled to the
    real width; a single word wider than the line is shrunk instead of being clipped.
    """
    k = img.width / 1080
    max_w = int(max_w * k)
    stroke = stroke * k
    size = max(8, int(size * scale * k))
    f = font(size, black)
    widest = max((f.getlength(w) for w in text.split()), default=0)
    if widest > max_w:
        size = max(8, int(size * max_w / widest))
        f = font(size, black)
    words, lines, cur = text.split(), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if f.getlength(test) <= max_w or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    lh = int(size * 1.12)
    total = lh * len(lines)
    W = img.width
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    y = cy - total // 2
    for ln in lines:
        x = (W - f.getlength(ln)) / 2
        d.text((x, y), ln, font=f, fill=fill + (255,), stroke_width=max(2, int(stroke * scale)),
               stroke_fill=(0, 0, 0, 255))
        y += lh
    if alpha < 1:
        a = layer.getchannel("A").point(lambda v: int(v * alpha))
        layer.putalpha(a)
    img.alpha_composite(layer)
    return total


_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍⬀-⯿]+")


def split_emoji(text: str) -> tuple[str, str]:
    """Text fonts can't draw emoji (they show as boxes), so render them separately."""
    emo = "".join(_EMOJI_RE.findall(text or ""))
    return re.sub(r"\s+", " ", _EMOJI_RE.sub("", text or "")).strip(), emo


def emoji_img(ch: str, size: int) -> Image.Image | None:
    if not ch or not Path(EMOJI_FONT).exists():
        return None
    try:
        f = ImageFont.truetype(EMOJI_FONT, 109)
        im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((80, 80), ch, font=f, embedded_color=True, anchor="mm")
        bbox = im.getbbox()
        if not bbox:
            return None
        return im.crop(bbox).resize((size, size), Image.LANCZOS)
    except Exception:
        return None


def make_overlay(W, H) -> Image.Image:
    """Top+bottom darkening gradient so captions read on any background."""
    g = np.zeros((H, 1), dtype=np.float32)
    yy = np.linspace(0, 1, H)
    g[:, 0] = np.clip(0.55 - yy * 2.2, 0, 1) * 200 + np.clip((yy - 0.45) * 1.6, 0, 1) * 170
    a = np.repeat(g, W, axis=1).astype(np.uint8)
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ov.putalpha(Image.fromarray(a))
    return ov


def punch_in(img: Image.Image, zoom: float, cx: float, cy: float) -> Image.Image:
    """Scale an image up around (cx, cy) and crop back to its size: an editor's jump-zoom."""
    W, H = img.size
    cw, ch = W / zoom, H / zoom
    x0 = min(max(cx - cx / zoom, 0), W - cw)
    y0 = min(max(cy - cy / zoom, 0), H - ch)
    return img.resize((W, H), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))


def ease_out_back(x: float) -> float:
    c1, c3 = 1.70158, 2.70158
    x = min(max(x, 0), 1)
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


# ---------------------------------------------------------------- design decisions

def _hex(c) -> str:
    return "#%02x%02x%02x" % tuple(int(v) for v in c)


def _lum(c) -> float:
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = c
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def choose_theme(topic: str, forced: str) -> dict:
    """Score each palette for caption legibility (white text contrast) and visual energy."""
    import colorsys
    jitter = int(hashlib.md5(topic.encode()).hexdigest(), 16)
    cands = []
    for i, (name, cols) in enumerate(THEMES.items()):
        mean = [sum(c[k] for c in cols) / 3 * 0.62 for k in range(3)]   # plasma renders ~62% brightness
        contrast = (1.05) / (_lum(mean) + 0.05)
        sat = sum(colorsys.rgb_to_hsv(*(v / 255 for v in c))[1] for c in cols) / 3
        variety = len({tuple(v // 64 for v in c) for c in cols}) / 3
        score = round(100 * (0.45 * min(contrast / 12, 1) + 0.35 * sat + 0.12 * variety)
                      + ((jitter >> (i * 3)) % 8), 1)
        cands.append({"name": name, "colors": [_hex(c) for c in cols], "contrast": round(contrast, 1),
                      "saturation": round(sat, 2), "score": score})
    cands.sort(key=lambda c: -c["score"])
    chosen = forced if forced in THEMES else cands[0]["name"]
    return {"candidates": cands, "chosen": chosen,
            "reason": "set in Settings" if forced in THEMES else "best contrast + energy score"}


def build_chunks(words: list[str], n: int) -> list[list[int]]:
    chunks, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        if len(cur) == n or re.search(r"[.,!?;:]$", w):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


# A caption may start with these: they open a new clause ("... jaanta hai | ki aap ...").
BREAK_BEFORE = set("aur lekin magar par toh to jab agar kyuki kyunki kyonki isliye taaki jisse jo "
                   "and but because so when if while which who that then or".split())
# ... and should not start with these: they belong to the word before ("test kar rahe | hain").
STICKY = set("hai hain tha thi the ho hota hoti hote hoga raha rahi rahe gaya gayi gaye ka ke ko se "
             "mein me ne wala wali wale kar karta karti karte deta deti dete".split())


def phrase_chunks(words: list[str], n: int) -> list[list[int]]:
    """Caption groups of about ``n`` words that follow the sentence.

    Run 16 cut "Aapka expensive smart TV jaanta hai ki aap usey test kar rahe hain." into
    "...jaanta hai" / "ki aap usey test kar rahe" / "hain." because it only counted words.
    Each clause (split at , . ! ? ; :) is now cut into the fewest near-even pieces of at
    most n words (n + 1 if that avoids a 1-2 word tail). A cut before a clause word such as
    "ki", "aur" or "because" earns points; a cut before "hai", "ke", "mein" costs points.
    """
    n = max(2, n)
    clauses, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        if re.search(r"[.,!?;:]['\")]*$", w):
            clauses.append(cur)
            cur = []
    if cur:
        clauses.append(cur)

    def key(i: int) -> str:
        return re.sub(r"[^\w]", "", words[i].lower())

    out: list[list[int]] = []
    for clause in clauses:
        L = len(clause)
        if L <= n + 1:  # fits (one extra word is better than a one-word caption after it)
            out.append(clause)
            continue
        # best[j] = (cost, cut list) for the first j words of the clause
        best: list[tuple[float, list[int]] | None] = [None] * (L + 1)
        best[0] = (0.0, [])
        for j in range(1, L + 1):
            for i in range(max(0, j - n - 1), j):
                if best[i] is None:
                    continue
                k = j - i
                cost = best[i][0] + 1.0 + 0.15 * (n - k) ** 2   # fewer, fuller lines
                if k == n + 1:
                    cost += 1.5
                if k <= 2:
                    cost += 4.0                                   # no 1-2 word scraps
                if j < L:                                         # the cut between word j-1 and j
                    nxt = key(clause[j])
                    if nxt in BREAK_BEFORE:
                        cost -= 1.2
                    if nxt in STICKY:
                        cost += 3.0
                if best[j] is None or cost < best[j][0]:
                    best[j] = (cost, best[i][1] + [j])
        cuts = best[L][1]
        start = 0
        for c in cuts:
            out.append(clause[start:c])
            start = c
    return [c for c in out if c]


def choose_font(words: list[str], W: int) -> dict:
    """Measure every candidate font on this script's actual caption lines."""
    lines = [" ".join(words[i] for i in ch).upper() for ch in build_chunks(words, 3)]
    cands = []
    for o in FONT_OPTIONS:
        if not Path(o["path"]).exists():
            continue
        f = ImageFont.truetype(o["path"], 92)
        widest = max(f.getlength(l) for l in lines) if lines else 1
        fit = min(1.0, (W - 80) / widest)
        score = round(100 * (0.5 * fit + 0.5 * o["heft"]), 1)
        cands.append({"name": o["name"], "css": o["css"], "weight": o["weight"], "fit": round(fit, 2),
                      "heft": o["heft"], "widest_px": int(widest), "score": score, "path": o["path"]})
    cands.sort(key=lambda c: -c["score"])
    return {"candidates": cands, "chosen": cands[0]["name"] if cands else "default",
            "reason": "widest caption fits the frame with the heaviest weight"}


def choose_chunking(words, times) -> dict:
    """Pick words-per-caption so each caption stays on screen ~0.7-1.2 s (readable, still punchy)."""
    cands = []
    for n in (2, 3, 4):
        chs = build_chunks(words, n)
        durs = [times[c[-1]][1] - times[c[0]][0] for c in chs]
        avg = sum(durs) / max(len(durs), 1)
        score = round(max(0, 100 - abs(avg - 0.95) * 110 - (8 if n == 4 else 0)), 1)
        cands.append({"words": n, "captions": len(chs), "avg_on_screen": round(avg, 2), "score": score})
    cands.sort(key=lambda c: -c["score"])
    return {"candidates": cands, "chosen": cands[0]["words"], "reason": "closest to ~1 s reading time per caption"}


MOTION_PRESETS = [
    {"name": "Hook pop-in", "curve": "ease-out-back", "ms": 350, "track": "titles"},
    {"name": "Active word pop", "curve": "scale 1.18 → 1", "ms": 120, "track": "captions"},
    {"name": "Scene crossfade", "curve": "linear", "ms": 250, "track": "background"},
    {"name": "Ken Burns / plasma drift", "curve": "continuous", "ms": 0, "track": "background"},
    {"name": "Bokeh orbs", "curve": "drift", "ms": 0, "track": "fx"},
    {"name": "Emoji scale-in", "curve": "ease-out-back", "ms": 350, "track": "fx"},
]


# ---------------------------------------------------------------- generated diagrams / charts

def _visual_words(text: str) -> list[str]:
    stop = {
        "the", "and", "for", "with", "from", "how", "why", "what", "does", "your", "this", "that",
        "into", "about", "under", "over", "are", "was", "were", "has", "have", "had", "its", "their",
        "our", "can", "could", "would", "should", "than", "then", "when", "where", "which", "while",
        "because", "between", "after", "before", "during", "each", "other", "some", "such", "only",
        "that", "these", "those", "there", "their", "been", "being", "also", "very", "more", "most",
    }
    return [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]+", text) if w.lower() not in stop]


def _wrap_lines(text: str, f: ImageFont.FreeTypeFont, max_w: int, max_lines: int = 3) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        test = (cur + " " + word).strip()
        if not cur or f.getlength(test) <= max_w:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,") + "…"
    return lines


def _fit_font(text: str, max_w: int, start: int = 110, minimum: int = 48) -> ImageFont.FreeTypeFont:
    size = start
    while size > minimum:
        f = font(size, True)
        if f.getlength(text) <= max_w:
            return f
        size -= 4
    return font(minimum, True)


def _center_lines(draw, lines: list[str], cx: int, y: int, f, fill, spacing: float = 1.15) -> None:
    for line in lines:
        draw.text((cx, y), line, font=f, fill=fill, anchor="ma")
        y += int(f.size * spacing)


def draw_phrase_caption(img: Image.Image, text: str, alpha: float) -> None:
    """A clean phrase-level caption: no word-by-word highlighting."""
    if not text or alpha <= 0:
        return
    W, H = img.size
    f = font(56, True)
    lines = _wrap_lines(text, f, W - 170, max_lines=3)
    line_h = int(f.size * 1.18)
    box_h = len(lines) * line_h + 36
    x0, y0, x1, y1 = 60, int(H * 0.73), W - 60, int(H * 0.73) + box_h
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((x0, y0, x1, y1), radius=24, fill=(5, 8, 15, int(185 * alpha)),
                        outline=(255, 255, 255, int(35 * alpha)), width=2)
    d.rounded_rectangle((x0 + 18, y0 + 18, x0 + 24, y1 - 18), radius=3,
                        fill=ACCENT + (int(230 * alpha),))
    _center_lines(d, lines, W // 2, y0 + 18, f, (255, 255, 255, int(255 * alpha)))
    img.alpha_composite(layer)


def _arrow(draw, x1: int, y1: int, x2: int, y2: int, color, width: int = 6) -> None:
    draw.line((x1, y1, x2, y2), fill=color, width=width)
    angle = math.atan2(y2 - y1, x2 - x1)
    size = 18
    p2 = (x2 - size * math.cos(angle - 0.55), y2 - size * math.sin(angle - 0.55))
    p3 = (x2 - size * math.cos(angle + 0.55), y2 - size * math.sin(angle + 0.55))
    draw.polygon([(x2, y2), p2, p3], fill=color)


def _extract_number(text: str) -> tuple[str, str] | None:
    m = re.search(
        r"(?<![\w.])(\d+(?:\.\d+)?)\s*(%|×|μs/day|μs|ms|ns|km/h|km|kg|cm|mm|meters?|metres?|"
        r"years?|days?|hours?|minutes?|seconds?|°C|m|s)?(?![A-Za-z])", text, re.I)
    if not m:
        return None
    return m.group(1), m.group(2) or ""


def draw_robot(img: Image.Image, x: int, y: int, scale: float, accent) -> None:
    """Small flat robot host drawn with Pillow (no external assets)."""
    d = ImageDraw.Draw(img)
    s = scale
    line = (20, 28, 48, 255)
    d.line((x + 50 * s, y, x + 50 * s, y - 20 * s), fill=accent + (255,), width=max(2, int(5 * s)))
    d.ellipse((x + 42 * s, y - 30 * s, x + 58 * s, y - 14 * s), fill=accent + (255,))
    d.rounded_rectangle((x, y, x + 100 * s, y + 78 * s), radius=int(20 * s),
                        fill=(22, 31, 51, 245), outline=accent + (240,), width=max(2, int(4 * s)))
    d.ellipse((x + 20 * s, y + 22 * s, x + 34 * s, y + 36 * s), fill=(255, 255, 255, 255))
    d.ellipse((x + 66 * s, y + 22 * s, x + 80 * s, y + 36 * s), fill=(255, 255, 255, 255))
    d.ellipse((x + 25 * s, y + 27 * s, x + 31 * s, y + 33 * s), fill=line)
    d.ellipse((x + 71 * s, y + 27 * s, x + 77 * s, y + 33 * s), fill=line)
    d.arc((x + 32 * s, y + 40 * s, x + 68 * s, y + 64 * s), 10, 170, fill=accent + (255,),
          width=max(2, int(4 * s)))
    d.rounded_rectangle((x + 18 * s, y + 84 * s, x + 82 * s, y + 138 * s), radius=int(14 * s),
                        fill=(22, 31, 51, 245), outline=accent + (220,), width=max(2, int(3 * s)))
    d.line((x + 18 * s, y + 98 * s, x - 8 * s, y + 116 * s), fill=accent + (230,), width=max(2, int(6 * s)))
    d.line((x + 82 * s, y + 98 * s, x + 108 * s, y + 86 * s), fill=accent + (230,), width=max(2, int(6 * s)))


def make_visual(topic: str, fact: str, W: int, H: int, robot: bool = True) -> dict:
    """Create a transparent diagram/chart overlay for one scene."""
    number = _extract_number(fact)
    low = fact.lower()
    if number:
        kind = "number"
    elif any(marker in low for marker in (
            "because", "cause", "causes", "allow", "allows", "use", "used", "uses", "using",
            "convert", "converts", "mean", "means", "lead to", "leads to", "result in",
            "results in", "turn", "turns")):
        kind = "process"
    else:
        kind = "concept"

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    x0, y0, x1, y1 = 60, int(H * 0.36), W - 60, int(H * 0.60)
    cx = (x0 + x1) // 2
    panel_h = y1 - y0
    d.rounded_rectangle((x0, y0, x1, y1), radius=32, fill=(7, 11, 22, 215),
                        outline=ACCENT + (190,), width=3)

    if kind == "number":
        value, unit = number
        d.text((x0 + 30, y0 + 24), "KEY NUMBER", font=font(26, True), fill=ACCENT)
        big = _fit_font(f"{value}{unit}", x1 - x0 - 100, start=112)
        d.text((cx, y0 + 115), f"{value}{unit}", font=big, fill=(255, 255, 255), anchor="mm")
        label_font = font(34, False)
        lines = _wrap_lines(fact, label_font, x1 - x0 - 110, max_lines=3)
        _center_lines(d, lines, cx, y0 + 205, label_font, (220, 226, 238))
        label = f"number · {value}{unit}"

    elif kind == "process":
        words = [w.upper() for w in _visual_words(fact)[:3]]
        while len(words) < 3:
            words.append(["INPUT", "PROCESS", "RESULT"][len(words)])
        node_h, gap = 92, 28
        total = 3 * node_h + 2 * gap
        start_y = y0 + (panel_h - total) // 2
        nx0, nx1 = x0 + 70, x1 - 70
        for i, label_text in enumerate(words):
            ny = start_y + i * (node_h + gap)
            d.rounded_rectangle((nx0, ny, nx1, ny + node_h), radius=22,
                                fill=(22, 31, 51, 245), outline=(100, 130, 180, 220), width=2)
            f = font(32, True)
            lines = _wrap_lines(label_text, f, nx1 - nx0 - 40, max_lines=2)
            _center_lines(d, lines, cx, ny + 18, f, (255, 255, 255))
            if i < 2:
                _arrow(d, cx, ny + node_h, cx, ny + node_h + gap, ACCENT, width=6)
        label = "flow diagram"

    else:
        topic_words = _visual_words(topic)
        center_text = " ".join(topic_words[:2]).upper() or "KEY IDEA"
        satellites = [w.upper() for w in _visual_words(fact)[:3]]
        while len(satellites) < 3:
            satellites.append("DETAIL")
        cy = (y0 + y1) // 2
        central = (cx - 180, cy - 65, cx + 180, cy + 65)
        positions = [
            (x0 + 35, y0 + 35, x0 + 295, y0 + 135),
            (x1 - 295, y0 + 35, x1 - 35, y0 + 135),
            (cx - 140, y1 - 120, cx + 140, y1 - 20),
        ]
        for box in positions:
            sx, sy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
            d.line((cx, cy, sx, sy), fill=(120, 150, 200, 180), width=5)
        d.rounded_rectangle(central, radius=28, fill=(35, 46, 75, 250), outline=ACCENT + (230,), width=3)
        f = _fit_font(center_text, 320, start=44, minimum=28)
        _center_lines(d, _wrap_lines(center_text, f, 320, 2), cx, cy - 28, f, (255, 255, 255))
        sf = font(27, True)
        for box, text in zip(positions, satellites):
            d.rounded_rectangle(box, radius=20, fill=(20, 29, 48, 245),
                                outline=(110, 140, 190, 220), width=2)
            lines = _wrap_lines(text, sf, box[2] - box[0] - 24, max_lines=2)
            _center_lines(d, lines, (box[0] + box[2]) // 2, box[1] + 18, sf, (230, 235, 248))
        label = "concept diagram"

    draw_robot(overlay, x1 - int(130 * max(0.45, min(0.8, H / 1920))),
               y1 + 12, max(0.45, min(0.8, H / 1920)), ACCENT) if robot else None
    return {"kind": kind, "label": label, "image": overlay}


def build_visuals(topic: dict, script: dict, bgs: list, W: int, H: int,
                  robot: bool = True) -> list[dict | None]:
    """Generate diagrams only where there is no stock photo to show."""
    if W < 480 or H < 640:
        return [None] * len(bgs)
    facts = [f.get("text", "") for f in (topic.get("research") or {}).get("facts", [])]
    visuals: list[dict | None] = [None] * len(bgs)
    for i in range(1, min(len(bgs), len(script["scenes"]) + 1)):
        if not isinstance(bgs[i], GradientBG):
            continue
        scene = script["scenes"][i - 1]
        fact = facts[i - 1] if i - 1 < len(facts) else scene.get("narration", "")
        if fact:
            visuals[i] = make_visual(topic["topic"], fact, W, H, robot=robot)
    return visuals


# ---------------------------------------------------------------- main render

# ---------------------------------------------------------------- HTML engine helpers

def choose_engine(ctx, vcfg: dict, planner_on: bool) -> str:
    """Pick the render engine and record why (HTML first, Pillow as the fallback)."""
    wanted = str(vcfg.get("engine", "html")).lower()
    ok, why = htmlvideo.available()
    html_reason = why
    if not planner_on:
        ok, html_reason = False, "the visual planner is off; the HTML engine draws from planner data"
    options = [
        decisions.option("html", 90, why=("browser drawing: GSAP motion, real fonts, Hindi shaping, "
                                          "CSS effects. " + html_reason)[:200],
                         rejected=not ok or wanted == "pillow"),
        decisions.option("pillow", 60, why="Python drawing: always available, fewer effects"),
    ]
    engine = "html" if ok and wanted != "pillow" else "pillow"
    decisions.decide(ctx, "video", "render engine", options, chosen=engine,
                     rule=f"configured engine '{wanted}'; Pillow is the fallback")
    return engine


def _jsonable(value):
    return json.loads(json.dumps(value, default=str))


# ---------------------------------------------------------------- free media (Phase 3)

RECAP_KINDS = ("number_card", "bar_chart", "line_chart", "table", "timeline")

MEDIA_DEFAULTS = {"free_photos": True, "max_free_photos": 4, "free_photo_seconds": 30, "source_page": True,
                  "sfx": True, "sfx_volume": 0.35, "animated_emoji": False, "depth_photos": True,
                  "lottie": True, "max_stickers": 3,
                  # CC BY photos too (the author is credited in the caption), and photos shown as a
                  # framed card in the scene instead of a dimmed background (HTML engine).
                  "credit_photos": True, "photo_cards": True}
# Phase 4 look: after-effects, GPU transitions, the presenter and 3D models (HTML engine only).
DESIGN_DEFAULTS = {"gpu_transitions": True, "grain": "auto", "light_leaks": True, "vignette": True,
                   "presenter": True, "models_3d": True, "cta_card": True}
PHOTO_CARD_MIN_SIDE = 600   # px: a smaller photo looks soft in a 980 px card
TEXT_KINDS = ("headline", "concept")  # a photo card goes before these; after a data card
# Depth maps are stretched to 0-1, so even a blank page has a high spread (grey card: 0.32).
# This only catches maps that come out uniform; the parallax is small enough for flat pictures.
MIN_DEPTH_SPREAD = 0.12
_WORLD: dict = {}


def media_settings(cfg: dict) -> dict:
    """The ``media:`` block of config.yaml with defaults filled in."""
    return {**MEDIA_DEFAULTS, **(cfg.get("media") or {})}


def design_settings(cfg: dict) -> dict:
    """The ``design:`` block of config.yaml with the Phase 4 defaults filled in."""
    return {**DESIGN_DEFAULTS, **(cfg.get("design") or {})}


def world_map() -> tuple[dict | None, list[str]]:
    """The bundled world map (TopoJSON) and its country names; (None, []) if not fetched."""
    if "map" not in _WORLD:
        path = library.LIBRARY / "maps" / "countries-110m.json"
        try:
            world = json.loads(path.read_text(encoding="utf-8"))
            objects = world["objects"]
            obj = objects.get("countries") or next(iter(objects.values()))
            names = sorted({(g.get("properties") or {}).get("name") for g in obj.get("geometries", [])}
                           - {None, ""})
        except (OSError, ValueError, KeyError, StopIteration, AttributeError):
            world, names = None, []
        _WORLD["map"] = (world, names)
    return _WORLD["map"]


# Verbs and time words say nothing about what a photo shows ("gps uses einstein").
NOT_VISUAL = set("use uses used using make makes made work works get gets go goes show shows keep keeps "
                 "take takes give gives help helps need needs become becomes happen happens every day days "
                 "really actually "
                 # Abstract words: run 20 searched "medical report" and the word "report" matched a
                 # 19th-century book plate of a coyote. A photo shows things, not reports or results.
                 "report reports data result results error errors rate rates issue issues problem problems "
                 "reason reasons fact facts update updates case cases point points record track version "
                 "value number numbers percent method process check checks test tests study studies analysis "
                 "claim claims prediction hype myth myths future risk risks crisis way thing things abstract "
                 "concept idea ideas truth secret secrets "
                 # Qualities and diagram words: run 26 searched "fast speed" and got children in fast
                 # motion; writers often add "icon" or "graph" ("efficiency speed icon").
                 "fast faster fastest speed slow slower big bigger small smaller new old high higher low lower "
                 "better best smart futuristic digital modern efficiency efficient performance powerful "
                 "icon icons graph graphs symbol illustration vector".split())


def photo_query(keyword: str) -> str:
    """A short search query (up to three key words) for the free photo libraries."""
    words = [w for w in dict.fromkeys(factcheck.terms(keyword, generic=False)) if w not in NOT_VISUAL]
    return " ".join(words[:3])  # "" = nothing a photo can show: no search


def _free_photo(ctx, keyword: str, label: str, cache: Path, W: int, H: int,
                deadline: float | None = None, credit_ok: bool = False, card: bool = False,
                query: str | None = None, context: str = "") -> tuple[Image.Image, dict] | None:
    """A free photo for a scene: a background (softened if it must be upscaled a lot) or,
    with ``card``, a sharp photo for a framed card (at least PHOTO_CARD_MIN_SIDE px)."""
    query = query or photo_query(keyword)
    if not query.strip():
        ctx.log(f"Free photo for {label}: skipped, '{keyword}' names nothing a photo can show")
        return None
    found = media_lib.find_photo(ctx, query, label, cache, deadline=deadline,
                                 credit_ok=credit_ok, min_side=PHOTO_CARD_MIN_SIDE if card else 0,
                                 context=context)
    if found is None:
        return None
    try:
        img = Image.open(found).convert("RGB")
    except Exception:
        return None
    meta = {}
    info = found.with_suffix(".json")
    if info.exists():
        try:
            meta = json.loads(info.read_text(encoding="utf-8"))
        except ValueError:
            meta = {}
    upscale = max(W * 1.18 / img.width, H * 1.18 / img.height)
    if not card and upscale > 1.6:  # a small background would look pixelated: blur reads as depth of field
        img = img.filter(ImageFilter.GaussianBlur(min(4.0, 0.9 * upscale)))
    credit = {"keyword": keyword, "source": meta.get("provider", "openverse"),
              "licence": meta.get("licence", "CC0"), "licence_name": meta.get("licence_name", ""),
              "page": meta.get("page", ""), "title": meta.get("title", ""), "creator": meta.get("creator", "")}
    credit["credit_line"] = media_lib.credit_line(credit)
    return img, credit


def hook_query(topic: dict) -> str:
    """Photo search words for the hook: the trend's own short name ("Gemini Titanium"), not the
    headline. Run 22 searched "architecture gemini titanium" from "The Architecture of 'Gemini
    Titanium'..." and showed a titanium-clad museum in Denver."""
    trend = factcheck.trend_title(topic)
    words = [w for w in factcheck.terms(trend, generic=False) if w not in NOT_VISUAL]
    return " ".join(dict.fromkeys(words)) if 1 <= len(words) <= 4 else photo_query(topic["topic"])


def hook_context(topic: dict) -> str:
    """What the reel is about besides the trend's name: the hook photo must share one of these
    words, so a name shared by another thing (Gemini the spacecraft) is not enough."""
    name = set(hook_query(topic).split())
    words = factcheck.terms(f"{topic.get('topic', '')} {topic.get('angle', '')} {topic.get('category', '')}",
                            generic=False)
    return " ".join(w for w in dict.fromkeys(words) if w not in name and w not in NOT_VISUAL)


def photo_card(img: Image.Image, credit: dict, scene: int, workdir: Path) -> dict:
    """A planner entry that shows a free photo as a framed card (reel.js C.photo)."""
    path = workdir / f"photo_{scene}.jpg"
    im = img.copy()
    im.thumbnail((1400, 1400))
    im.save(path, quality=88)
    who = re.sub(r"\s+", " ", credit.get("creator") or "").strip()
    lic = credit.get("licence_name") or credit.get("licence") or ""
    return {"kind": "photo", "renderer": "native", "label": "Photo",
            "data": {"src": path.resolve().as_uri(), "width": im.width, "height": im.height,
                     "credit": (f"Photo: {who[:40]} · {lic}" if who else f"Photo · {lic}").strip(" ·"),
                     "keyword": credit.get("keyword", "")},
            "fact": "", "source": credit.get("page", ""), "source_title": credit.get("title", "")[:80],
            "score": 80.0, "photo": True}


CTA_ICONS = {"like": "heart", "comment": "message-circle", "share": "send", "save": "bookmark", "tick": "circle-check"}


def cta_card_entry(script: dict, plan_scenes: list[dict], visual_plan: list[dict | None],
                   cta_title: str, seconds: float) -> dict | None:
    """The ending card (reel.js C.cta): a recap of up to three key points, the CTA in big type,
    its question, and the like/comment/share/save buttons animating in.

    Runs 22 and 23 ended on the recap number card three beats in a row ("5x verified
    vulnerabilities" under "Comment mein batao"), which had nothing to do with the ask.
    """
    icons = {k: (icon_lib.named(n) or {}).get("svg", "") for k, n in CTA_ICONS.items()}
    if not icons["comment"]:
        return None
    data_scenes = {e["scene_index"] for e in visual_plan if e and e["kind"] in RECAP_KINDS}
    story = [ps for ps in plan_scenes if ps.get("kind") == "scene" and ps.get("title")]
    ranked = [ps for ps in story if ps["i"] in data_scenes] + [ps for ps in story if ps["i"] not in data_scenes]
    recap = [ps["title"] for ps in sorted(ranked[:3], key=lambda ps: ps["i"])]
    question = next((s.strip() for s in re.split(r"(?<=[?!.])\s+", script.get("cta") or "") if "?" in s), "")
    return {"kind": "cta", "renderer": "native", "label": "Comment card", "scene_index": None,
            "data": {"text": cta_title, "question": question[:140], "recap": recap, "icons": icons,
                     "seconds": round(max(1.5, seconds), 2)}, "source": "", "source_title": ""}


def place_photo_card(entry: dict, card: dict, n_beats: int, title: str = "") -> bool:
    """Put a photo card into a scene's pictures; False if the scene has no room for it.

    Before a headline or concept (a photo explains more than words on a card), after a data
    card (the number is the point; the photo is beat 2). Never more pictures than beats: the
    last beat card goes when the scene is full. A headline that only repeats the scene title
    goes too when the other pictures fill the beats (the title is shown above the photo).
    """
    parts = [dict(entry)] + [dict(a) for a in entry.get("alternates") or []]
    if entry["kind"] not in TEXT_KINDS and n_beats < 2:
        return False
    if entry["kind"] in TEXT_KINDS:
        main = {k: v for k, v in entry.items() if k not in ("alternates", "approved", "options")}
        echo = visual_engine.repeats_title(main, title) and len(parts) >= n_beats
        new_parts = [card] + ([] if echo else [main]) + parts[1:]
    else:
        new_parts = [parts[0], card] + parts[1:]
    while len(new_parts) > max(1, n_beats) and any(p.get("beat_card") for p in new_parts[2:]):
        last = max(k for k, p in enumerate(new_parts) if k >= 2 and p.get("beat_card"))
        new_parts.pop(last)
    head = new_parts[0]
    keep = {k: entry[k] for k in ("scene_index", "options", "approved", "fact_match", "fact_matched", "brief")
            if k in entry}
    entry.clear()
    entry.update({**head, **keep, "alternates": [
        {k: v for k, v in p.items() if k not in ("alternates", "approved", "options")} for p in new_parts[1:]]})
    entry["reason"] = (head.get("reason") or f"{head['kind']} first") + " · free photo card added"
    return True


def add_free_photos(ctx, wanted: list[int], bgs: list, plan_scenes: list[dict], keywords: list[str],
                    cache: Path, W: int, H: int, msettings: dict, engine: str, style_pack: str | None,
                    credits: list[dict], workdir: Path, visual_plan: list[dict | None] | None = None,
                    beats: list | None = None, topic: dict | None = None) -> tuple[int, float]:
    """Search free photos for ``wanted`` scenes; returns (photos found, seconds).

    Runs after the style pack is chosen. With the HTML engine a story scene's photo becomes a
    framed photo card among its pictures (place_photo_card); the hook's photo is a background.
    Light packs (Editorial Light, Paper Tutorial) cover a background with a 78% white tint, so
    they only search for photo cards. The time budget is strict: every request gets only the
    seconds that are left (run 20's search took 70 s of a 30 s budget).
    """
    if not wanted:
        return 0, 0.0
    budget = max(0.0, float(msettings.get("free_photo_seconds", 30)))
    light = engine == "html" and style_pack in styles.LIGHT_PACKS
    # Story scenes show their photo as a framed card (sharp, not dimmed); only the hook keeps a
    # photo background. Light packs had no photos at all (run 23: 12 white text cards in a row).
    cards_on = engine == "html" and bool(msettings.get("photo_cards", True)) and visual_plan is not None
    by_scene = {e["scene_index"]: e for e in (visual_plan or []) if e}
    if light:
        wanted = [i for i in wanted if cards_on and i in by_scene]
        if not wanted:
            label = styles.pack(style_pack)["label"]
            decisions.decide(ctx, "media", "free photos", [
                decisions.option("search free photos", 0, rejected=True,
                                 why=f"the '{label}' pack covers photo backgrounds with a white tint, and "
                                     "photo cards are off"),
                decisions.option("skip the search", 70, why=f"saves up to {budget:g}s")],
                chosen="skip the search", rule="search only when the reel can show the photos")
            ctx.log(f"Free photos: skipped, the '{label}' pack hides photo backgrounds under a white tint")
            return 0, 0.0
    credit_ok = bool(msettings.get("credit_photos", True))
    started = time.time()
    deadline = started + budget
    left, found = int(msettings.get("max_free_photos", 4)), 0
    for i in wanted:
        if left <= 0:
            break
        if time.time() > deadline:
            ctx.log(f"Free photos: time budget of {budget:g}s used up; remaining scenes use the drawn background",
                    "warn")
            break
        as_card = cards_on and i in by_scene
        n_beats = len(beats[i]) if beats and i < len(beats) else 1
        if as_card and by_scene[i]["kind"] not in TEXT_KINDS and n_beats < 2:
            continue  # one beat with a data card: the number matters more than a photo
        left -= 1
        keyword = keywords[min(i, len(keywords) - 1)]
        hook = i == 0 and bool(topic)
        # A photo card must also share a word with what the scene says: run 26's "100x faster" scene
        # searched "motion" and got a bird in flight (no word of the scene in it).
        scene_words = (f"{plan_scenes[i].get('narration', '')} {plan_scenes[i].get('title', '')}"
                       if as_card and not hook else "")
        free = _free_photo(ctx, keyword, f"scene {i}", cache, W, H, deadline, credit_ok=credit_ok, card=as_card,
                           query=hook_query(topic) if hook else None,
                           context=hook_context(topic) if hook else scene_words)
        if free is None:
            continue
        credits.append(free[1])
        found += 1
        if as_card:
            entry = by_scene[i]
            backup = json.loads(json.dumps(entry, default=str))
            try:
                placed = place_photo_card(entry, photo_card(free[0], free[1], i, workdir), n_beats,
                                          plan_scenes[i].get("title", ""))
            except Exception as e:  # a photo must never cost the reel its visuals
                entry.clear()
                entry.update(backup)
                placed = False
                ctx.log(f"Free photo: scene {i} card not added ({type(e).__name__}: {e})", "warn")
            if placed:
                plan_scenes[i].update({"visual": "Photo", "free_photo": True})
                ctx.log(f"Free photo: scene {i} shows '{free[1]['title'][:50]}' as a photo card "
                        f"({free[1].get('licence_name') or free[1]['licence']})")
            else:
                credits.remove(free[1])
                found -= 1
            continue
        bg = PhotoBG(free[0], W, H, i)
        bg.free = True  # a background behind the cards, never the scene's main visual
        bgs[i] = bg
        plan_scenes[i].update({"bg": "photo", "free_photo": True})
        bg.frame(0.3).resize((180, 320)).save(workdir / f"bg_{i}.jpg", quality=82)
    if isinstance(bgs[0], PhotoBG):
        for j, ps in enumerate(plan_scenes):
            if ps.get("kind") == "loop":  # the loop line flows back into the hook: same picture
                bgs[j] = bgs[0]
                ps.update({"bg": "photo", "free_photo": True})
    return found, time.time() - started


def photo_depth(photo: Path, out: Path, cache: Path | None) -> tuple[Path | None, float, str]:
    """(depth PNG, depth spread, why) for a 2.5D photo; no PNG if the photo is too flat or fails.

    The spread is the standard deviation of the depth map (0 = everything equally far). A map
    that came out uniform has nothing to separate, so that photo keeps the plain zoom.
    """
    try:
        made = depth.depth_map(photo, out, cache)
    except Exception as e:  # a broken model or photo must never stop the render
        return None, 0.0, f"depth estimate failed ({type(e).__name__})"
    if made is None:
        return None, 0.0, "depth model not downloaded (python -m reelforge.library extras)"
    with Image.open(made) as im:
        spread = float(np.asarray(im, dtype=np.float32).std() / 255.0)
    if spread < MIN_DEPTH_SPREAD:
        return None, spread, f"too flat for parallax (depth spread {spread:.2f} < {MIN_DEPTH_SPREAD})"
    return made, spread, f"depth spread {spread:.2f}"


def _bg_spec(bg, i: int, workdir: Path, W: int, H: int, fps: int, window: tuple[float, float],
             transition: float, depth_cache: Path | None = None) -> dict:
    """Describe one scene background for the browser.

    ``depth_cache`` turns on 2.5D photos (None = off): photos get a depth map for the parallax.
    """
    if isinstance(bg, VideoBG):
        count = htmlvideo.frames_needed(window[0], window[1], fps, transition)
        return htmlvideo.extract_frames(bg.path, workdir / "html_frames" / f"bg_{i}", W, H, fps, count)
    if isinstance(bg, PhotoBG):
        path = workdir / f"bg_photo_{i}.jpg"
        bg.img.convert("RGB").save(path, quality=90)
        spec = {"type": "photo", "src": path.as_uri(), "zoom_in": bool(bg.zoom_in),
                "dx": float(bg.dx), "dy": float(bg.dy)}
        if depth_cache is not None:
            made, spread, why = photo_depth(path, workdir / f"bg_depth_{i}.png", depth_cache)
            spec["depth_note"] = why
            if made is not None:
                spec["depth"] = made.as_uri()
                spec["depth_spread"] = round(spread, 3)
        return spec
    colors = [_hex(tuple(int(v) for v in c)) for c in getattr(bg, "c", [])]
    return {"type": "gradient", "colors": colors, "seed": int(getattr(bg, "seed", i) or i)}


def _visual_spec(entry: dict | None, with_alts: bool = True) -> dict | None:
    """A planner entry as the browser component needs it (None = no overlay)."""
    if not entry or entry.get("kind") in ("asset", "manim_scene"):
        return None
    spec = {"kind": entry["kind"], "label": entry.get("label", ""),
            "data": {} if entry["kind"] == "local_asset" else _jsonable(entry.get("data") or {}),
            "source_title": entry.get("source_title") or ""}
    if entry["kind"] == "local_asset":
        asset = entry.get("asset") or {}
        spec["asset_src"] = Path(asset.get("path", "")).resolve().as_uri() if asset.get("path") else ""
    if with_alts:
        spec["alts"] = [s for s in (_visual_spec(a, False) for a in entry.get("alternates", [])) if s]
    return spec


def _record_design(ctx, theme_d: dict, font_d: dict, chunk_d: dict, caption_mode: str) -> None:
    decisions.decide(ctx, "video", "colour theme", [
        decisions.option(c["name"], c["score"], why=f"contrast {c['contrast']}, saturation {c['saturation']}")
        for c in theme_d["candidates"]], chosen=theme_d["chosen"], rule=theme_d["reason"], detail_lines=3)
    font_opts = []
    for c in font_d["candidates"]:
        pts, br = decisions.parts(fits_frame=(100 * c["fit"], 0.5), heaviness=(100 * c["heft"], 0.5))
        font_opts.append(decisions.option(c["name"], pts, br, why=f"widest caption {c['widest_px']}px"))
    if font_opts:
        decisions.decide(ctx, "video", "caption font", font_opts, chosen=font_d["chosen"],
                         rule=font_d["reason"], detail_lines=3)
    if caption_mode == "karaoke":
        decisions.decide(ctx, "video", "words per caption", [
            decisions.option(f"{c['words']} words", c["score"], why=f"{c['avg_on_screen']}s on screen")
            for c in chunk_d["candidates"]], chosen=f"{chunk_d['chosen']} words", rule=chunk_d["reason"],
            detail_lines=3)


def _lottie_for(emoji: str) -> dict | None:
    path = library.emoji_lottie(emoji)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def pick_stickers(plan_scenes: list[dict], anims: list[dict], limit: int = 3) -> dict[int, dict]:
    """{scene index: animation} for your Lottie files whose tags a scene's words name.

    Story scenes and the CTA only (the hook has its big title card); each file is used once
    and at most ``limit`` scenes get one, so stickers stay a surprise.
    """
    out: dict[int, dict] = {}
    used: set[str] = set()
    for ps in plan_scenes:
        if len(out) >= limit or ps.get("kind") not in ("scene", "cta"):
            continue
        said = {factcheck.stem(w) for w in factcheck.terms(f"{ps.get('narration', '')} {ps.get('title', '')}",
                                                           generic=False)}
        best = None
        for a in anims:
            if a["file"] in used:
                continue
            hits = said & {factcheck.stem(str(t).lower()) for t in a.get("tags", [])}
            if hits and (best is None or len(hits) > len(best[0])):
                best = (hits, a)
        if best:
            used.add(best[1]["file"])
            out[ps["i"]] = {**best[1], "hits": sorted(best[0])}
    return out


def _gl_plan(scenes: list[dict], shaders: dict) -> dict | None:
    """The ``gl`` block: shaders used and the [start, end, scene, name] window of each GPU transition.

    A scene whose GPU shader is missing gets a crossfade instead, so it never arrives as a cut.
    """
    used, windows = {}, []
    for sc in scenes:
        motion = sc.get("motion") or {}
        name = str(motion.get("transition", ""))
        if not name.startswith("gl:"):
            continue
        key = name[3:]
        if sc["i"] == 0 or key not in shaders:
            motion["transition"] = "crossfade"
            continue
        used[key] = shaders[key]
        end = min(sc["start"] + styles.GL_SECONDS, sc["end"])
        windows.append([sc["start"], round(end, 4), sc["i"], key])
    return {"shaders": used, "windows": windows, "seconds": styles.GL_SECONDS} if windows else None


def build_composition(*, vcfg, W, H, FPS, total, words, times, chunk_d, caption_mode, kinds, scene_t,
                      beats, bgs, plan_scenes, visual_plan, cta_index, recap_entry, colors,
                      workdir: Path, style_pack: str | None = None, motion_plan: list[dict] | None = None,
                      msettings: dict | None = None, credits: list[str] | None = None,
                      design: dict | None = None, presenter: dict | None = None,
                      cta_entry: dict | None = None) -> dict:
    """Everything the browser needs to draw the reel, as plain JSON.

    ``style_pack`` and ``motion_plan`` come from styles.py; without them reel.js uses its
    default look, so older compositions still render. ``credits`` collects credit lines for
    any CC BY asset that was used (only the optional animated emoji need one). ``design``
    sets the after-effects; ``presenter`` is characters.presenter_spec().
    """
    XF = max(0.0, float(vcfg.get("transition_seconds", 0.25)))
    msettings = msettings or {}
    design = design or {}
    by_scene = {e["scene_index"]: e for e in visual_plan if e}
    motion_by_scene = {m["scene"]: m for m in motion_plan or []}
    depth_cache = None
    if msettings.get("depth_photos") and style_pack and any(isinstance(b, PhotoBG) for b in bgs):
        depth_cache = config.DATA / "cache"
        depth_cache.mkdir(parents=True, exist_ok=True)
    stickers = (pick_stickers(plan_scenes, library.lottie_animations(), int(msettings.get("max_stickers", 3)))
                if msettings.get("lottie") and style_pack else {})
    scenes, lottie_used = [], False
    for i, (a, b) in enumerate(scene_t):
        entry = by_scene.get(i)
        if i == cta_index and entry is None and cta_entry is not None:
            entry = cta_entry
        elif i == cta_index and entry is None and recap_entry is not None:
            entry = {**recap_entry, "alternates": []}
        ps = plan_scenes[i]
        scene = {
            "i": i, "kind": kinds[i], "start": round(a, 4), "end": round(b, 4),
            "title": ps.get("title", ""), "emoji": ps.get("emoji", ""),
            "bg": _bg_spec(bgs[i], i, workdir, W, H, FPS, (a, b), XF, depth_cache),
            "beats": [[round(x, 4), round(y, 4)] for x, y in beats[i]],
            "visual": _visual_spec(entry),
        }
        if i in motion_by_scene:
            m = motion_by_scene[i]
            scene["motion"] = {"enter": m["enter"], "transition": m["transition"], "emphasis": m["emphasis"]}
        if msettings.get("animated_emoji") and scene["emoji"]:
            anim = _lottie_for(scene["emoji"])
            if anim is not None:
                scene["emoji_lottie"] = anim
                lottie_used = True
        if i in stickers:
            try:
                scene["sticker"] = json.loads(Path(stickers[i]["path"]).read_text(encoding="utf-8"))
                scene["sticker_info"] = {k: stickers[i].get(k, "") for k in ("file", "license", "source", "author")}
                scene["sticker_info"]["matched"] = stickers[i]["hits"]
                credit = str(stickers[i].get("credit") or "").strip()  # only if your manifest asks for one
                if credit and credits is not None and credit not in credits:
                    credits.append(credit)
            except (OSError, ValueError):
                pass
        scenes.append(scene)
    if lottie_used and credits is not None and library.NOTO_CREDIT not in credits:
        credits.append(library.NOTO_CREDIT)
    gl = _gl_plan(scenes, library.gl_transitions()) if any(
        str((sc.get("motion") or {}).get("transition", "")).startswith("gl:") for sc in scenes) else None
    if caption_mode == "phrase":
        n = max(2, min(12, int(vcfg.get("caption_words", 6))))
        spans = [[times[ch[0]][0], times[ch[-1]][1], " ".join(words[k] for k in ch)]
                 for ch in phrase_chunks(words, n) if ch]
        captions = {"mode": "phrase", "spans": spans}
    elif caption_mode == "karaoke":
        captions = {"mode": "karaoke", "words": [[w, s, e] for w, (s, e) in zip(words, times)],
                    "chunks": build_chunks(words, chunk_d["chosen"])}
    else:
        captions = {"mode": "off"}
    theme_hex = [_hex(c) for c in colors]
    comp = {
        "width": W, "height": H, "fps": FPS, "duration": round(total, 4), "transition": XF,
        "theme": {"colors": theme_hex, "accent": _hex(ACCENT)},
        "show": {"titles": bool(vcfg.get("show_titles", True)), "emoji": bool(vcfg.get("show_emoji", True)),
                 "progress": bool(vcfg.get("show_progress_bar", True)),
                 "robot": bool(vcfg.get("robot_host", True))},
        "captions": captions, "scenes": scenes,
    }
    if style_pack:
        comp["style"] = styles.style_spec(style_pack, theme_hex, _hex(ACCENT))
        comp["style"]["fx"] = styles.fx_spec(style_pack, design)
    if gl:
        comp["gl"] = gl
    if presenter:
        comp["presenter"] = presenter
    has_3d = any(v.get("kind") == "model3d" for sc in scenes if sc.get("visual")
                 for v in [sc["visual"]] + list(sc["visual"].get("alts") or []))
    has_depth = any(sc["bg"].get("depth") for sc in scenes)
    if gl or has_3d or has_depth:
        comp["webgl"] = True  # the browser needs WebGL; htmlvideo may use the graphics chip
    fonts_css = library.fonts_css_uri()
    if fonts_css:
        comp["fonts_css"] = fonts_css
    if any((sc.get("visual") or {}).get("kind") == "map"
           or any(a.get("kind") == "map" for a in (sc.get("visual") or {}).get("alts", []))
           for sc in scenes):
        world = world_map()[0]
        if world is not None:
            comp["map"] = world
    return comp


def add_sound_effects(ctx, wav: Path, comp: dict, msettings: dict, workdir: Path,
                      notes: dict | None = None, report: dict | None = None) -> Path:
    """Mix the generated sound effects under the voice; returns the audio file to use.

    The sound director (sound.plan_sound) picks the effects for the style pack, the sound
    supervisor (sound.supervise_mix) turns down any effect that covers a word. ``notes`` are
    the director's per-scene wishes; ``report`` receives the mix statistics for the sound QA.
    """
    volume = max(0.0, min(1.0, float(msettings.get("sfx_volume", 0.35))))
    wanted = bool(msettings.get("sfx")) and volume > 0
    placed, why_off = 0, "turned off in Settings (media.sfx)" if not msettings.get("sfx") else "volume is 0"
    stats: dict = {}
    if wanted:
        try:
            plan = sound.plan_sound(ctx, comp, (comp.get("style") or {}).get("pack"), msettings, notes)
            stats = sound.supervise_mix(ctx, wav, workdir / "voice_sfx.wav", plan, float(comp.get("duration", 0)))
            placed, volume = stats["placed"], plan["volume"]
            why_off = "no sound moments in this reel" if not placed else why_off
        except Exception as e:  # never lose the voice track over an effect
            placed, why_off = 0, f"mixing failed ({type(e).__name__})"
    if report is not None:
        report.update(stats or {"placed": 0, "masked": [], "plan": {"dropped": []}})
    kinds = sorted({name for _, name, _ in (stats.get("plan") or {}).get("events", [])}) if placed else []
    decisions.decide(ctx, "audio", "sound effects", [
        decisions.option("voice + sound effects", 80 if placed else 0,
                         why=(f"{placed} sounds ({', '.join(kinds)}) at volume {volume:g}: whoosh on "
                              "transitions, pop on cards, ticks for typing, ding on the CTA") if placed else why_off,
                         rejected=not placed),
        decisions.option("voice only", 60, why="cleaner, nothing under the voice")],
        chosen="voice + sound effects" if placed else "voice only",
        rule="media.sfx setting; effects are generated by the project, so they are free and need no credit")
    if placed:
        ctx.log(f"Sound effects: {placed} placed ({', '.join(kinds)}) at volume {volume:g}")
        return workdir / "voice_sfx.wav"
    return wav


def finish_audio(ctx, wav: Path, workdir: Path, vcfg: dict) -> tuple[Path, dict | None]:
    """Bring the final voice track (with sound effects) to the target loudness.

    ``video.loudness_lufs`` (default -14) is the target; 0 turns it off. If FFmpeg cannot
    measure the file the voice is used as recorded: a quiet reel beats a failed render.
    """
    target = float(vcfg.get("loudness_lufs", loudness.DEFAULT_TARGET) or 0)
    if not target:
        return wav, None
    out = workdir / "voice_final.wav"
    try:
        res = loudness.normalize(wav, out, target, float(vcfg.get("true_peak_db", loudness.DEFAULT_TRUE_PEAK)))
    except Exception as e:
        ctx.log(f"Loudness: could not normalise ({type(e).__name__}); using the voice as recorded", "warn")
        return wav, None
    ctx.log(f"Loudness: {res['before']:.1f} → {res['after']:.1f} LUFS (target {target:g}; {res['mode']} "
            f"gain {res['gain_db']:+.1f} dB; true peak {res['true_peak']:.1f} dBTP)")
    return out, res


def record_effects(ctx, comp: dict, design: dict, msettings: dict, gpu_mode: str) -> dict:
    """Log the Phase 4 choices (after-effects, GPU transitions, presenter, 2.5D, 3D, stickers,
    graphics chip) with points, and return a short summary for the Studio."""
    fx = (comp.get("style") or {}).get("fx") or {"grain": 0, "vignette": 0, "leaks": []}
    fx_on = fx["grain"] > 0 or fx["vignette"] > 0 or bool(fx["leaks"])
    fx_text = (f"grain {fx['grain']:g}, light leaks {'on' if fx['leaks'] else 'off'}, vignette {fx['vignette']:g}")
    decisions.decide(ctx, "video", "after-effects", [
        decisions.option("film look", 80 if fx_on else 0, rejected=not fx_on,
                         why=fx_text + " (drawn in the browser, no assets)" if fx_on else "all three are off"),
        decisions.option("clean frame", 55, why="no grain, leaks or vignette: sharpest text, smaller file")],
        chosen="film look" if fx_on else "clean frame",
        rule="the style pack's look; Settings design.grain / light_leaks / vignette override it")

    windows = (comp.get("gl") or {}).get("windows") or []
    names = sorted({w[3] for w in windows})
    if windows:
        gl_why = f"{len(windows)} scene changes: {', '.join(names)} (gl-transitions, MIT)"
    elif not design.get("gpu_transitions", True):
        gl_why = "turned off in Settings (design.gpu_transitions)"
    elif not library.gl_transitions():
        gl_why = "shaders not downloaded (python -m reelforge.library extras)"
    else:
        gl_why = "the motion plan chose CSS moves for every scene change"
    decisions.decide(ctx, "motion", "GPU transitions", [
        decisions.option("GPU shader transitions", 85 if windows else 0, why=gl_why, rejected=not windows),
        decisions.option("CSS transitions only", 70, why="crossfade / zoom / wipe drawn by GSAP; one screenshot per frame")],
        chosen="GPU shader transitions" if windows else "CSS transitions only",
        rule="design.gpu_transitions + downloaded shaders; each costs 3 screenshots per frame for 0.7 s")

    p = comp.get("presenter")
    robot = bool((comp.get("show") or {}).get("robot"))
    mouth = (p or {}).get("mouth", "")
    open_pct = round(100 * mouth.count("1") / max(1, len(mouth))) if p else 0
    if p:
        look = p["look"]
        p_why = (f"Open Peeps (CC0): hair {look['hair']}, skin {look['skin']}, glasses {look['glasses']}; "
                 f"lip-sync from the voice, mouth open on {open_pct}% of frames, {len(p.get('blinks', [])) // 3} blinks")
    elif not design.get("presenter", True):
        p_why = "turned off in Settings (design.presenter)"
    else:
        p_why = "Open Peeps not downloaded (python -m reelforge.library extras)"
    decisions.decide(ctx, "video", "presenter", [
        decisions.option("Open Peeps presenter", 85 if p else 0, why=p_why, rejected=not p),
        decisions.option("robot host", 60 if robot else 0, why="the drawn robot under cards" if robot
                         else "video.robot_host is off", rejected=not robot or bool(p)),
        decisions.option("no host", 45, why="cards and captions only")],
        chosen="Open Peeps presenter" if p else "robot host" if robot else "no host",
        rule="design.presenter first, then video.robot_host; same topic = same person")

    photos = [sc for sc in comp["scenes"] if sc["bg"].get("type") == "photo"]
    deep = [sc for sc in photos if sc["bg"].get("depth")]
    if photos and msettings.get("depth_photos"):
        notes = "; ".join(f"scene {sc['i']}: {sc['bg'].get('depth_note', '')}" for sc in photos)
        decisions.decide(ctx, "video", "2.5D photos", [
            decisions.option("depth parallax", 80 if deep else 0, rejected=not deep,
                             why=f"{len(deep)}/{len(photos)} photos ({notes})"[:220]),
            decisions.option("plain zoom", 60, why="Ken Burns zoom and pan")],
            chosen="depth parallax" if deep else "plain zoom",
            rule=f"Depth Anything V2 Small (Apache-2.0) on the CPU; a uniform depth map (spread < "
                 f"{MIN_DEPTH_SPREAD}) keeps the zoom")

    models = sorted({v["data"].get("model", "") for sc in comp["scenes"] if sc.get("visual")
                     for v in [sc["visual"]] + list(sc["visual"].get("alts") or []) if v.get("kind") == "model3d"})
    stickers = [(sc["i"], sc["sticker_info"]["file"]) for sc in comp["scenes"] if sc.get("sticker_info")]
    if models:
        ctx.log(f"3D: {', '.join(models)} (Poly Haven, CC0) on a turning card")
    if stickers:
        ctx.log("Lottie stickers: " + ", ".join(f"scene {i} {f}" for i, f in stickers))
    elif msettings.get("lottie") and not library.lottie_animations():
        ctx.log("Lottie stickers: none (assets/lottie/manifest.json lists no animations yet)")

    gpu = htmlvideo.wants_gpu(comp, gpu_mode)
    decisions.decide(ctx, "video", "graphics chip", [
        decisions.option("graphics chip (ANGLE / Direct3D 11)", 80 if gpu else 0, rejected=not gpu,
                         why="WebGL layers in this reel" if comp.get("webgl") else f"video.gpu is '{gpu_mode}'"),
        decisions.option("software (SwiftShader)", 70 if not gpu else 40,
                         why="proven path, identical on every PC; WebGL still works, only slower")],
        chosen="graphics chip (ANGLE / Direct3D 11)" if gpu else "software (SwiftShader)",
        rule=f"video.gpu '{gpu_mode}': auto = graphics chip only when the reel has WebGL layers; "
             "falls back to software if the chip gives no WebGL")
    return {"fx": fx, "gl_transitions": [[round(w[0], 2), w[3]] for w in windows], "presenter": bool(p),
            "presenter_look": (p or {}).get("look"), "depth_photos": len(deep), "photos": len(photos),
            "models": models, "stickers": stickers, "gpu_planned": gpu}


def summarise_visuals(visual_plan: list[dict | None]) -> list[dict]:
    """The planner's choices per scene, for the visual points and the Studio."""
    return [{"scene": entry["scene_index"], "kind": entry["kind"],
             "renderer": entry["renderer"], "score": entry.get("score"),
             "reason": entry.get("reason"), "fact_match": entry.get("fact_match"),
             "brief": entry.get("brief"),
             "alternate": (entry.get("alternates") or [{}])[0].get("kind"),
             "beat_cards": sum(1 for a in entry.get("alternates") or [] if a.get("beat_card"))}
            for entry in visual_plan if entry]


def direct_edit(ctx, topic: dict, engine: str, style_pack: str | None, plan_scenes: list[dict],
                visual_plan: list[dict | None], beats: list, words: list[str], times: list, sfx: list
                ) -> tuple[dict, dict | None]:
    """The director's edit review (HTML engine only). Returns (sound notes, review summary)."""
    dcfg = director_stage.settings(ctx.cfg)
    if engine != "html" or not visual_plan or not dcfg["enabled"] or not dcfg["edit_review"]:
        return {}, None
    try:
        summary = director_stage.edit_summary(plan_scenes, visual_plan, beats, words, times, sfx,
                                              styles.pack(style_pack)["label"] if style_pack else "default")
        edit, src = director_stage.review_edit(ctx, topic, summary)
        if src == "offline":
            ctx.log("Director: no AI provider is available, so the edit was not reviewed")
            return {}, None
        options, notes = director_stage.apply_edit(ctx, edit, visual_plan, beats, words, times, plan_scenes)
        director_stage.record_edit(ctx, edit, src, options)
    except Exception as e:  # the director advises; it can never stop a render
        ctx.log(f"Director edit review skipped ({type(e).__name__}: {str(e)[:120]})", "warn")
        return {}, None
    story = getattr(ctx, "director_story", None) or {}
    parts = [p for p in (story.get("points"), edit["points"]) if p is not None]
    breakdown = ([{"criterion": "story review", "value": story["points"], "weight": 0.5,
                   "points": round(story["points"] * 0.5, 1)}] if story.get("points") is not None else []) + [
        {"criterion": "edit review", "value": edit["points"], "weight": 0.5 if story else 1.0,
         "points": round(edit["points"] * (0.5 if story else 1.0), 1)}]
    decisions.score(ctx, "director", round(sum(parts) / len(parts), 1), breakdown,
                    (story.get("big_picture") or "; ".join(edit.get("notes") or []))[:140])
    applied = [o["name"] for o in options if not o["rejected"]]
    return notes, {"points": edit["points"], "scores": edit["scores"], "notes": edit.get("notes") or [],
                   "applied": applied, "rejected": [f"{o['name']} ({o['why']})" for o in options if o["rejected"]],
                   "swapped": any(a.startswith("swap_visual") for a in applied), "sound_notes": notes}


def render_qa(ctx, out: Path, total: float) -> dict | None:
    """QA of the finished file: streams, duration, black frames, frozen picture, size."""
    try:
        stats = qa.video_stats(out, htmlvideo.FFMPEG)
    except Exception as e:  # QA must never cost the reel
        ctx.log(f"Render QA skipped ({type(e).__name__})", "warn")
        return None
    return qa.review(ctx, "render", qa.render_checks(stats, total, sync=getattr(ctx, "sync_stats", None)))


def _render_html(ctx, *, vcfg, W, H, FPS, total, nframes, wav, music, msettings=None, sound_notes=None,
                 **comp_args) -> dict | None:
    """Render with the browser engine. Returns None (after recording why) if it fails."""
    workdir: Path = ctx.workdir
    out, thumb = workdir / "reel.mp4", workdir / "thumb.jpg"
    label = f"Render {nframes} frames @ {FPS}fps"
    msettings = msettings or {}
    gpu_mode = str(vcfg.get("gpu", "auto")).lower()
    try:
        comp = build_composition(vcfg=vcfg, W=W, H=H, FPS=FPS, total=total, workdir=workdir,
                                 msettings=msettings, **comp_args)
        (workdir / "composition.json").write_text(json.dumps(comp, indent=2, ensure_ascii=False),
                                                  encoding="utf-8")
        effects = record_effects(ctx, comp, comp_args.get("design") or {}, msettings, gpu_mode)
        sound_stats: dict = {}
        audio = add_sound_effects(ctx, wav, comp, msettings, workdir, notes=sound_notes, report=sound_stats)
        audio, loud = finish_audio(ctx, audio, workdir, vcfg)
        try:
            sound.review(ctx, wav, sound_stats, loud, float(vcfg.get("loudness_lufs", loudness.DEFAULT_TARGET) or 0),
                         float(vcfg.get("true_peak_db", loudness.DEFAULT_TRUE_PEAK)), len(comp_args.get("words") or []))
        except Exception as e:  # the sound QA must never cost the reel
            ctx.log(f"Sound QA skipped ({type(e).__name__}: {str(e)[:100]})", "warn")

        def progress(pct, fi, n):
            ctx.progress(pct, f"rendering frame {fi}/{n}")
            ctx.step(label, "running", f"{pct}% · frame {fi} · browser")

        workers = htmlvideo.render_workers(nframes, vcfg.get("render_workers", "auto"))
        encoder = htmlvideo.pick_encoder(vcfg.get("encoder", "auto"))
        render_args = dict(wav=audio, out=out, total=total, fps=FPS, crf=int(vcfg.get("crf", 19)),
                           music=music[0] if music else None, music_volume=float(vcfg.get("music_volume", 0.12)),
                           thumb=thumb, preview=workdir / "preview.jpg", on_progress=progress,
                           on_preview=ctx.preview, log=ctx.log, gpu=gpu_mode)
        try:
            stats = htmlvideo.render(comp, workers=workers, encoder=encoder, **render_args)
        except Exception as e:
            if workers == 1 and encoder == "cpu":
                raise
            # Several browsers at once can run out of memory on a small PC, and a graphics driver can
            # refuse the hardware encoder: try once with one browser and the CPU encoder.
            ctx.log(f"Render with {workers} browsers and the {encoder} encoder failed ({type(e).__name__}: "
                    f"{str(e)[:160]}); rendering again with one browser and the CPU encoder", "warn")
            stats = htmlvideo.render(comp, workers=1, encoder="cpu", **render_args)
        effects["gpu"] = stats.get("gpu", False)
        effects["workers"] = stats.get("workers", 1)
        effects["encoder"] = stats.get("encoder", "cpu")
    except Exception as e:
        reason = f"{type(e).__name__}: {str(e)[:220]}"
        ctx.log(f"HTML engine failed ({reason}); rendering with Pillow instead", "warn")
        decisions.decide(ctx, "video", "render engine (retry)", [
            decisions.option("html", 0, why=reason, rejected=True),
            decisions.option("pillow", 60, why="fallback after the browser render failed")],
            chosen="pillow", rule="use Pillow when the HTML engine fails")
        ctx.step(label, "running", "HTML failed · Pillow fallback")
        return None
    render_qa(ctx, out, total)
    ctx.step(label, "done", f"{total:.1f}s video · {stats['frames_per_second']} frames/s · "
                            f"{stats.get('workers', 1)} browser(s)")
    ctx.log(f"Render time: {stats['seconds']}s for {stats['frames']} frames with {stats.get('workers', 1)} "
            f"browser(s) at once ({stats['frames_per_second']} frames/s, "
            f"{ {'amf': 'AMD', 'nvenc': 'NVIDIA', 'qsv': 'Intel'}.get(stats.get('encoder'), 'CPU')} encoder)")
    ctx.step("Encode H.264 + AAC", "done", f"{out.stat().st_size / 1e6:.1f} MB")
    ctx.step("Thumbnail", "done" if thumb.exists() else "skipped", "frame @0.9s")
    return {"video_path": str(out), "thumb_path": str(thumb), "size_mb": out.stat().st_size / 1e6,
            "frames_per_second": stats["frames_per_second"], "loudness": loud, "effects": effects,
            "render_seconds": stats.get("seconds")}


def render(ctx, topic: dict, script: dict, title: str) -> dict:
    vcfg = ctx.cfg["video"]
    caption_mode = vcfg.get("caption_mode", "phrase")
    W = max(16, int(vcfg["width"]) // 2 * 2)
    H = max(16, int(vcfg["height"]) // 2 * 2)
    FPS = max(1, min(60, int(vcfg["fps"])))
    workdir: Path = ctx.workdir
    loop = script.get("loop_line") or ""
    if loop and is_open_ended(loop) and not (ctx.cfg.get("script") or {}).get("seamless_loop", False):
        # Older scripts (and re-renders) may still carry an unfinished loop line.
        ctx.log(f"Ending: dropped the unfinished loop line '{loop}' so the reel ends on a full sentence")
        script = {**script, "loop_line": ""}
    narration = full_narration(script)

    ctx.step("Voice synthesis", "running", vcfg["voice"].split("-")[-1].replace("Neural", ""))
    wav, dur, marks = synthesize(ctx, narration, workdir)
    max_pause = max(0.0, float(vcfg.get("max_pause_seconds", 0.35)))
    removed = 0.0
    if marks and max_pause > 0:
        dur, marks, removed = tighten_pauses(wav, marks, max_pause)
        if removed >= 0.05:
            ctx.log(f"Pacing: removed {removed:.1f}s of dead air (pauses capped at {max_pause:.2f}s)")
    ctx.step("Voice synthesis", "done", f"{dur:.1f}s audio" + (f" · −{removed:.1f}s pauses" if removed >= 0.05 else ""))
    ctx.step("Word alignment", "running")
    words = narration.split()
    times = align_words(words, marks, dur)
    ctx.step("Word alignment", "done", f"{len(words)} words · {len(marks)} timings")
    # End shortly after the last spoken word (the TTS file has ~0.8 s of trailing silence).
    # The word timings can miss the last words, so the audio itself is checked too: the
    # video never ends before the voice has gone quiet.
    end_pad = max(0.2, min(1.5, float(vcfg.get("end_padding_seconds", 0.7))))
    speech_end = max((e for _, e in times), default=dur) if marks else dur
    heard_end = last_sound(wav)
    if marks:
        try:
            ctx.sync_stats = qa.sync_stats(times, heard_end)
            if not qa.sync_check(ctx.sync_stats)["ok"]:
                ctx.log(f"Word timing: {qa.sync_check(ctx.sync_stats)['detail']}; captions and scenes may "
                        "not match the voice", "warn")
        except AttributeError:
            pass  # a test context that does not take attributes
    if heard_end > speech_end + 0.05:
        ctx.log(f"Ending: the voice is still audible until {heard_end:.2f}s (word timings end at "
                f"{speech_end:.2f}s); the video runs to the end of the voice", "warn")
        speech_end = heard_end
    total = min(dur, speech_end) + end_pad
    nframes = int(total * FPS)

    # Scene windows by word index
    segs = [script["hook"]] + [s["narration"] for s in script["scenes"]] + [script["cta"]]
    kinds = ["hook"] + ["scene"] * len(script["scenes"]) + ["cta"]
    if script.get("loop_line"):
        segs.append(script["loop_line"])
        kinds.append("loop")
    cta_index = len(script["scenes"]) + 1
    cta_title = split_emoji(script.get("cta_on_screen") or "")[0] or "FOLLOW FOR MORE"
    bounds, idx = [], 0
    for s in segs:
        n = len(s.split())
        bounds.append((idx, idx + n))
        idx += n
    # Contiguous windows: each scene runs from its first word until the next scene's first word
    starts = [times[a][0] if a < len(times) else dur for a, _ in bounds]
    starts[0] = 0.0
    for k in range(1, len(starts)):
        starts[k] = max(starts[k], starts[k - 1] + 0.05)
    scene_t = [(starts[k], starts[k + 1] if k + 1 < len(starts) else total) for k in range(len(starts))]

    # Backgrounds per scene
    ctx.step("Design analysis", "running", "theme · font · pacing")
    theme_d = choose_theme(topic["topic"], vcfg.get("theme", "auto"))
    theme = theme_d["chosen"]
    colors = THEMES.get(theme, THEMES["neon"])
    font_d = choose_font(words, W)
    _black_override[:] = [c["path"] for c in font_d["candidates"][:1]]
    chunk_d = choose_chunking(words, times)
    ctx.step("Design analysis", "done", f"{theme} · {font_d['chosen']} · {chunk_d['chosen']} words/caption")
    _record_design(ctx, theme_d, font_d, chunk_d, caption_mode)
    keywords = [hook_query(topic)] + [s["visual_keyword"] for s in script["scenes"]] + [topic["topic"], topic["topic"]]
    bgs, photos, clips, asset_credits = [], 0, 0, []
    free_photos = 0
    cache = config.DATA / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    use_video = vcfg.get("use_stock_video", True)
    msettings = media_settings(ctx.cfg)
    design = design_settings(ctx.cfg)
    free_left = int(msettings.get("max_free_photos", 4)) if msettings.get("free_photos") else 0
    want_free: list[int] = []  # scenes for the free-photo search, done once the style pack is known
    ctx.step("Scene backgrounds", "running",
             "Pexels video" if use_video and config.env("PEXELS_API_KEY")
             else "stock photos" if config.env("PEXELS_API_KEY")
             else "free photos (CC0 / public domain)" if free_left else "procedural")
    for i in range(len(segs)):
        if kinds[i] == "loop" and bgs:
            # The loop line flows back into the hook, so it reuses the hook's look.
            first = bgs[0]
            bgs.append(VideoBG(first.path, W, H, FPS, scene_t[i][1] - scene_t[i][0])
                       if isinstance(first, VideoBG) else first)
            continue
        keyword = keywords[min(i, len(keywords) - 1)]
        clip = fetch_pexels_video(keyword, cache, W, H) if use_video else None
        if clip is not None:
            path, credit = clip
            bgs.append(VideoBG(path, W, H, FPS, scene_t[i][1] - scene_t[i][0]))
            clips += 1
            asset_credits.append(credit)
            continue
        img = fetch_pexels(keyword, cache)
        if img is not None:
            bgs.append(PhotoBG(img, W, H, i))
            photos += 1
            continue
        # No Pexels photo: the free CC0 / public-domain libraries may fill hook and story scenes
        # (the CTA shows a recap card). The search waits until the style pack is chosen, because
        # a light pack covers photos with a white tint and the search would be wasted (run 20: 70 s).
        if free_left > 0 and kinds[i] in ("hook", "scene"):
            want_free.append(i)
        rot = colors[i % 3:] + colors[:i % 3]
        bgs.append(GradientBG(rot, W, H, seed=i * 7 + 3))
    ctx.step("Scene backgrounds", "done", f"{len(segs)} scenes · {theme}"
                                          + (" · free photos after the style pack" if want_free else ""))
    plan_scenes = []
    for i, bg in enumerate(bgs):
        thumb_i = workdir / f"bg_{i}.jpg"
        (bg.frame(0.3) if isinstance(bg, PhotoBG) else bg.frame(scene_t[i][0] + 0.5)).resize((180, 320)).save(thumb_i, quality=82)
        sc_i = script["scenes"][i - 1] if 0 < i <= len(script["scenes"]) else None
        plan_scenes.append({
            "i": i, "kind": kinds[i], "start": round(scene_t[i][0], 2), "end": round(scene_t[i][1], 2),
            "narration": segs[i],
            "title": (split_emoji(script["hook_on_screen"])[0] if kinds[i] in ("hook", "loop") else
                      split_emoji(sc_i["on_screen_text"])[0] if sc_i else cta_title),
            "emoji": (split_emoji(script["hook_on_screen"])[1][:2] if kinds[i] in ("hook", "loop") else
                      (sc_i.get("emoji") or "") if sc_i else "👉"),
            "keyword": keywords[min(i, len(keywords) - 1)],
            "bg": ("video" if isinstance(bg, VideoBG) else "photo" if isinstance(bg, PhotoBG) else "gradient"),
            "thumb": f"bg_{i}.jpg"})
    for i, bg in enumerate(bgs):
        if getattr(bg, "free", False):
            plan_scenes[i]["free_photo"] = True
    visual_plan = []
    if vcfg.get("generated_visuals", True) and ctx.cfg.get("visuals", {}).get("planner_enabled", True):
        # Free photos stay backgrounds; only Pexels media may replace a scene's data visual.
        stock_flags = [isinstance(bg, VideoBG) or (isinstance(bg, PhotoBG) and not getattr(bg, "free", False))
                       for bg in bgs]
        media_ctx = {"countries": world_map()[1], "source_page": None}
        # 3D models are drawn only by the browser; the Pillow engine would show a plain headline.
        html_likely = str(vcfg.get("engine", "html")).lower() != "pillow" and htmlvideo.available()[0]
        if design["models_3d"] and html_likely:
            media_ctx["models"] = library.models()
        if msettings.get("source_page") and topic.get("url"):
            ctx.step("Source page", "running", re.sub(r"^https?://(www\.)?", "", topic["url"])[:40])
            shot = media_lib.screenshot_page(topic["url"], workdir / "source_page.jpg")
            if shot and shot.get("src"):
                media_ctx["source_page"] = shot
                ctx.step("Source page", "done", f"{shot['width']}x{shot['height']} screenshot")
                ctx.log(f"Source page: captured {topic['url']} for a browser-window scene")
            else:
                why = (shot or {}).get("refused", "no screenshot")
                ctx.step("Source page", "skipped", why)
                ctx.log(f"Source page: not used ({why})")
        visual_plan = visual_engine.plan_visuals(topic, script, ctx.cfg, stock_flags, media=media_ctx)
        visuals = visual_engine.render_visuals(
            visual_plan, W, H, colors, ACCENT, workdir, ctx.log,
            robot=vcfg.get("robot_host", True))
        for i, visual in enumerate(visuals):
            if visual and visual.get("video_path"):
                bgs[i] = VideoBG(Path(visual["video_path"]), W, H, FPS,
                                 scene_t[i][1] - scene_t[i][0])
                visuals[i] = None
                plan_scenes[i]["bg"] = "manim"
        for i, entry in enumerate(visual_plan):
            if entry and i < len(plan_scenes):
                plan_scenes[i]["visual"] = entry["label"]
                plan_scenes[i]["visual_score"] = entry.get("score")
                plan_scenes[i]["visual_reason"] = entry.get("reason")
        (workdir / "visual_plan.json").write_text(
            json.dumps(visual_plan, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    else:
        visuals = (build_visuals(topic, script, bgs, W, H, robot=vcfg.get("robot_host", True))
                   if vcfg.get("generated_visuals", True) else [None] * len(bgs))
    visuals = (list(visuals) + [None] * len(segs))[:len(segs)]
    # CTA recap: bring back the strongest data visual while asking viewers to save/comment.
    # Only a sourced number, chart, table or timeline makes a good recap; run 17 re-showed a
    # wordy "HOW IT WORKS" card under "Keep AI Open".
    data_entries = [e for e in visual_plan if e and e["kind"] in RECAP_KINDS
                    and visuals[e["scene_index"]] is not None]
    recap_entry = None
    if visuals[cta_index] is None and data_entries:
        recap_entry = max(data_entries, key=lambda e: e.get("score", 0))
        visuals[cta_index] = {**visuals[recap_entry["scene_index"]], "alts": []}
        ctx.log(f"CTA recap: re-showing scene {recap_entry['scene_index']} ({recap_entry['label']})")
    for entry in visual_plan:
        if entry and entry.get("options"):
            title_i = plan_scenes[entry["scene_index"]]["title"] if entry["scene_index"] < len(plan_scenes) else ""
            note = f"fact match {entry.get('fact_match')}" + (
                f" · brief '{entry['brief']['requested']}'" if entry.get("brief", {}).get("requested") not in (None, "auto")
                else "")
            decisions.decide(ctx, "visuals", f"scene {entry['scene_index']} '{title_i[:30]}'",
                             entry["options"], chosen=entry["kind"],
                             rule="highest points that the supervisor approves", note=note, detail_lines=3)
    for i, visual in enumerate(visuals):
        if visual:
            plan_scenes[i]["visual"] = visual["label"]
    visual_count = sum(1 for visual in visuals if visual)
    ctx.log(f"Visual overlays: {visual_count} generated diagrams/cards")

    # Beats: no single picture is held longer than ~max_beat_seconds.
    max_beat = max(0.0, float(vcfg.get("max_beat_seconds", 4)))
    beats = plan_beats(scene_t, bounds, words, times, max_beat)
    for i, scene_beats in enumerate(beats):
        plan_scenes[i]["beats"] = [[round(x, 2), round(y, 2)] for x, y in scene_beats]
    if visual_plan:
        # Every beat its own picture: beats after a scene's visuals get a card of the key words spoken then.
        context = " ".join(f.get("text", "") for f in (topic.get("research") or {}).get("facts", []))
        added = visual_engine.fill_beats(visual_plan, beats, words, times, plan_scenes, f"{context} {topic['topic']}")
        cards = [(e["scene_index"], a["data"]["text"]) for e in visual_plan if e
                 for a in e.get("alternates") or [] if a.get("beat_card")]
        if added:
            ctx.log(f"Beat cards: {added} beat(s) get a card of the words spoken then: "
                    + "; ".join(f"scene {i} '{t}'" for i, t in cards[:6]))
    beat_lengths = [y - x for scene_beats in beats for x, y in scene_beats]
    longest = max(beat_lengths, default=0.0)
    pacing = {"max_beat_seconds": max_beat, "beats": len(beat_lengths),
              "longest_beat": round(longest, 2),
              "average_beat": round(sum(beat_lengths) / max(1, len(beat_lengths)), 2),
              "dead_air_removed": round(removed, 2), "tail_seconds": round(total - min(dur, speech_end), 2)}
    ctx.log(f"Pacing: {pacing['beats']} beats, average {pacing['average_beat']}s, longest "
            f"{pacing['longest_beat']}s · ends {pacing['tail_seconds']}s after the last word")
    pts, br, why = scoring.pacing_points(pacing)
    decisions.score(ctx, "pacing", pts, br, why)
    visual_summary = summarise_visuals(visual_plan)
    pts, br, why = scoring.visual_points(visual_summary)
    decisions.score(ctx, "visuals", pts, br, why)
    research_base = (topic.get("research") or {}).get("points")
    if visual_summary and research_base:
        # Now that every scene has its fact match, re-score research by what it actually backs.
        pts, br, why = scoring.research_coverage(research_base, [e.get("fact_match") for e in visual_summary])
        decisions.score(ctx, "research", pts, br, why)
        ctx.log(f"Research coverage: {why} → research {pts:.1f}/100")
    planner_on = bool(visual_plan)
    engine = choose_engine(ctx, vcfg, planner_on)
    style_pack, motion_plan, presenter = None, [], None
    if engine == "html":
        # Style pack (fonts, colours, background, card style) and the motion plan
        # (title entrance, transition, emphasis per scene) are only drawn by the browser.
        style_pack = styles.choose_pack(ctx, ctx.cfg, topic, script, [e["kind"] for e in visual_plan if e])
        gl_have = set(library.gl_transitions()) if design["gpu_transitions"] else set()
        motion_plan = styles.plan_motion(ctx, style_pack, plan_scenes, topic["topic"],
                                         gl_on=bool(gl_have), gl_have=gl_have)
        if design["presenter"]:
            # Clothes in the pack's accent colour, so the host belongs to the reel's look.
            clothing = styles.css_vars(style_pack, [_hex(c) for c in colors], _hex(ACCENT))["--accent"]
            try:
                presenter = characters.presenter_spec(wav, FPS, total, topic["topic"], clothing,
                                                      voice=vcfg.get("voice"))
            except Exception as e:  # a presenter problem must not stop the reel
                ctx.log(f"Presenter: not drawn ({type(e).__name__}: {str(e)[:120]})", "warn")
            if presenter:
                ctx.log(f"Presenter: Open Peeps ({presenter['look']['gender']} host for voice "
                        f"{vcfg.get('voice')}: {presenter['look']['hair']}, glasses "
                        f"{presenter['look']['glasses']}, beard {presenter['look']['facial_hair']}) · mouth open on "
                        f"{100 * presenter['mouth'].count('1') // max(1, len(presenter['mouth']))}% of frames")
        for m in motion_plan:
            if m["scene"] < len(plan_scenes):
                plan_scenes[m["scene"]]["motion"] = {k: m[k] for k in ("enter", "transition", "emphasis")}
        ctx.log(f"Design: style pack '{styles.pack(style_pack)['label']}' · motion "
                + ", ".join(f"{m['enter']}/{m['transition']}" for m in motion_plan[:4])
                + (" …" if len(motion_plan) > 4 else ""))
    # Free photos now that the look is known: photo cards join the scenes' pictures, the hook's
    # photo is a background.
    cards_before = sum(1 for e in visual_plan if e for p in [e] + (e.get("alternates") or []) if p.get("photo"))
    free_photos, photo_seconds = add_free_photos(ctx, want_free, bgs, plan_scenes, keywords, cache, W, H,
                                                 msettings, engine, style_pack, asset_credits, workdir,
                                                 visual_plan=visual_plan if visual_plan else None, beats=beats,
                                                 topic=topic)
    if visual_plan and sum(1 for e in visual_plan if e for p in [e] + (e.get("alternates") or [])
                           if p.get("photo")) > cards_before:
        visual_summary = summarise_visuals(visual_plan)
        pts, br, why = scoring.visual_points(visual_summary)
        decisions.score(ctx, "visuals", pts, br, why + " (with photo cards)")
        (workdir / "visual_plan.json").write_text(
            json.dumps(visual_plan, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    if asset_credits:
        (workdir / "assets.json").write_text(json.dumps(asset_credits, indent=2, ensure_ascii=False),
                                             encoding="utf-8")
    procedural = len(segs) - photos - clips - free_photos
    ctx.log(f"Backgrounds: {clips} video clips, {photos} stock photos, {free_photos} free photos, "
            f"{procedural} procedural ({theme} theme)"
            + (f" · photo search took {photo_seconds:.0f}s" if want_free and photo_seconds else ""))
    # Where the sound effects will land, so the Studio can show them on their own track.
    sfx_preview: list[list] = []
    if engine == "html" and msettings.get("sfx"):
        by_index = {e["scene_index"]: e for e in visual_plan if e}
        motion_by = {m["scene"]: m for m in motion_plan}
        lite_scenes = []
        for i, (a, _b) in enumerate(scene_t):
            entry = by_index.get(i) or (recap_entry if i == cta_index else None)
            lite_scenes.append({"start": a, "kind": kinds[i], "motion": motion_by.get(i),
                                "visual": {"kind": entry["kind"], "data": entry.get("data") or {}} if entry else None})
        sfx_preview = [[round(t, 2), name] for t, name, _g in media_lib.sfx_events({"scenes": lite_scenes,
                                                                                      "duration": total})]
    # The director checks the edit (pictures per beat, transitions, sound) and may ask for small changes.
    sound_notes, edit_review = direct_edit(ctx, topic, engine, style_pack, plan_scenes, visual_plan, beats, words,
                                           times, sfx_preview)
    if edit_review and edit_review.get("swapped"):
        visual_summary = summarise_visuals(visual_plan)
        pts, br, why = scoring.visual_points(visual_summary)
        decisions.score(ctx, "visuals", pts, br, why + " (after the director's changes)")
    if visual_plan:
        qa.review(ctx, "visuals", qa.visual_checks(visual_plan, beats, plan_scenes))
    music = sorted((config.ASSETS / "music").glob("*.mp3"))
    plan = {"duration": round(total, 2), "fps": FPS, "width": W, "height": H, "frames": nframes,
            "director": edit_review,
            "sfx": sfx_preview, "loudness_target": float(vcfg.get("loudness_lufs", loudness.DEFAULT_TARGET) or 0),
            "crf": int(vcfg.get("crf", 19)),
            "engine": engine, "style_pack": style_pack, "motion_plan": motion_plan,
            "media": {"free_photos": free_photos, "sfx": bool(msettings.get("sfx")),
                      "source_page": any(e and e["kind"] == "source_page" for e in visual_plan)},
            "caption_mode": caption_mode, "visual_plan": visual_summary, "pacing": pacing,
            "theme": theme, "theme_colors": [_hex(c) for c in colors], "accent": _hex(ACCENT),
            "scenes": plan_scenes, "words": [[w, round(a, 2), round(b, 2)] for w, (a, b) in zip(words, times)],
            "decisions": {"theme": theme_d, "font": font_d, "chunking": chunk_d},
            "motion": MOTION_PRESETS, "audio": {"voice": vcfg["voice"], "duration": round(dur, 2),
                                                 "music": music[0].name if music else None}}
    ctx.partial("video", {"plan": plan})
    ctx.step(f"Render {nframes} frames @ {FPS}fps", "running", "0%")
    # credit lines the caption must carry (only CC BY assets add one: photos, animated emoji)
    credits: list[str] = list(dict.fromkeys(c["credit_line"] for c in asset_credits if c.get("credit_line")))

    if engine == "html":
        cta_entry = None
        if design.get("cta_card", True) and style_pack and kinds[cta_index] == "cta":
            cta_entry = cta_card_entry(script, plan_scenes, visual_plan, cta_title,
                                       scene_t[cta_index][1] - scene_t[cta_index][0])
            if cta_entry:
                plan_scenes[cta_index]["visual"] = cta_entry["label"]
                ctx.log(f"CTA: comment card with a recap of {len(cta_entry['data']['recap'])} point(s)")
        result = _render_html(
            ctx, vcfg=vcfg, W=W, H=H, FPS=FPS, total=total, nframes=nframes, wav=wav, words=words,
            times=times, chunk_d=chunk_d, caption_mode=caption_mode, kinds=kinds, scene_t=scene_t,
            beats=beats, bgs=bgs, plan_scenes=plan_scenes, visual_plan=visual_plan,
            cta_index=cta_index, recap_entry=recap_entry, colors=colors, music=music,
            style_pack=style_pack, motion_plan=motion_plan, msettings=msettings, credits=credits,
            design=design, presenter=presenter, sound_notes=sound_notes, cta_entry=cta_entry)
        if result is not None:
            plan["effects"] = result.get("effects")
            plan["render_seconds"] = result.get("render_seconds")
            for bg in bgs:
                if isinstance(bg, VideoBG):
                    bg.close()
            size_mb = result["size_mb"]
            ctx.log(f"Rendered {W}x{H} @ {FPS}fps, {total:.1f}s, {nframes} frames, {size_mb:.1f} MB "
                    f"(HTML engine, {result['frames_per_second']} frames/s)")
            return {"video_path": result["video_path"], "thumb_path": result["thumb_path"],
                    "duration": round(total, 2), "fps": FPS, "frames": nframes, "resolution": f"{W}x{H}",
                    "size_mb": round(size_mb, 1), "theme": theme, "stock_photos": photos,
                    "free_photos": free_photos, "credits": credits, "loudness": result.get("loudness"),
                    "word_timings": len(marks), "voice_engine": getattr(ctx, "voice_engine", "edge"), "plan": plan, "pacing": pacing, "engine": "html"}
        plan["engine"] = "pillow"

    overlay = make_overlay(W, H)
    hook_txt, hook_emo = split_emoji(script["hook_on_screen"])
    hook_emoji = emoji_img(hook_emo[:2], 170) if hook_emo else None
    scene_titles = [hook_txt] + [split_emoji(s["on_screen_text"])[0] for s in script["scenes"]] + [cta_title]
    emojis = ([hook_emoji]
              + [emoji_img(s.get("emoji", "") or split_emoji(s["on_screen_text"])[1][:2], 150) for s in script["scenes"]]
              + [emoji_img("👉", 150)])
    if script.get("loop_line"):
        scene_titles.append(hook_txt)
        emojis.append(hook_emoji)
    punch_cache: dict[int, Image.Image] = {}
    px = W / 1080  # layout sizes below are written for a 1080 px wide frame

    # Captions: clean phrase cards by default, karaoke word-pop as an option.
    chunks = build_chunks(words, chunk_d["chosen"])
    chunk_of = {}
    for ci, ch in enumerate(chunks):
        for i in ch:
            chunk_of[i] = ci
    phrase_spans = []
    if caption_mode == "phrase":
        for ch in phrase_chunks(words, max(2, min(12, int(vcfg.get("caption_words", 6))))):
            if ch:
                phrase_spans.append((times[ch[0]][0], times[ch[-1]][1],
                                     " ".join(words[i] for i in ch)))

    out = workdir / "reel.mp4"
    music = sorted((config.ASSETS / "music").glob("*.mp3"))
    final_audio, _ = finish_audio(ctx, wav, workdir, vcfg)
    cmd = [FFMPEG, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", str(final_audio)]
    if music:
        # normalize=0: amix would otherwise halve the voice to make room for the music.
        cmd += ["-stream_loop", "-1", "-i", str(music[0]),
                "-filter_complex",
                f"[2:a]volume={vcfg.get('music_volume', 0.12)}[m];[1:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
                "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf",
            str(max(0, min(51, int(vcfg.get("crf", 19))))), "-pix_fmt", "yuv420p",
            "-r", str(FPS), "-g", str(FPS * 2), "-c:a", "aac", "-b:a", "192k",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    thumb = workdir / "thumb.jpg"
    XF = float(vcfg.get("transition_seconds", 0.25))  # crossfade seconds
    bar_bg = Image.new("RGBA", (W, 12), (255, 255, 255, 60))
    show_titles = vcfg.get("show_titles", True)
    show_emoji = vcfg.get("show_emoji", True)
    show_progress = vcfg.get("show_progress_bar", True)
    last_pct = -1
    try:
        for fi in range(nframes):
            t = fi / FPS
            si = next((k for k, (a, b) in enumerate(scene_t) if a <= t < b), len(scene_t) - 1)
            a, b = scene_t[si]
            p = (t - a) / max(b - a, 1e-3)
            scene_beats = beats[si]
            bi = next((k for k, (x, y) in enumerate(scene_beats) if x <= t < y), len(scene_beats) - 1)
            beat_start = scene_beats[bi][0]
            is_card = kinds[si] in ("hook", "loop")
            visual = visuals[si] if si < len(visuals) else None
            bg = bgs[si]
            frame = bg.frame(p) if isinstance(bg, (PhotoBG, VideoBG)) else bg.frame(t)
            if si > 0 and 0 <= t - a < XF:  # crossfade from previous scene
                pb = bgs[si - 1]
                prev = pb.frame(1.0) if isinstance(pb, (PhotoBG, VideoBG)) else pb.frame(t)
                frame = Image.blend(prev, frame, min(max((t - a) / XF, 0.0), 1.0))
            if bi % 2 == 1 and visual is None and not is_card:
                frame = punch_in(frame, 1.08, W / 2, H / 2)  # jump-zoom: the beat changes visibly
            frame = frame.convert("RGBA")
            frame.alpha_composite(overlay)

            # Generated diagram / chart for this scene (no API key needed)
            if visual is not None:
                images = [visual["image"]] + list(visual.get("alts") or [])
                if bi > 0 and len(images) == 1:
                    key = id(visual["image"])
                    if key not in punch_cache:
                        punch_cache[key] = punch_in(visual["image"], 1.07, W / 2, H * 0.46)
                    visual_img = punch_cache[key] if bi % 2 == 1 else visual["image"]
                else:
                    visual_img = images[bi % len(images)]
                fade_from = a if bi == 0 else beat_start
                fade_len = 0.35 if bi == 0 else 0.18
                if t - fade_from < fade_len and (bi == 0 or len(images) > 1):
                    visual_img = visual_img.copy()
                    level = min(1.0, (t - fade_from) / fade_len)
                    alpha = visual_img.getchannel("A").point(lambda v, f=level: int(v * f))
                    visual_img.putalpha(alpha)
                frame.alpha_composite(visual_img, (0, int(4 * math.sin(t * 2.0))))

            # Scene title (top third) with pop-in. Scene titles show on the first beat only;
            # later beats drop them so the picture changes (CTA keeps its message).
            st = scene_titles[si] if si < len(scene_titles) else ""
            k = ease_out_back((t - a) / 0.35)
            if show_titles and is_card:
                # Hook card (and the loop line that flows back into it): big centred text
                em = emojis[si] if show_emoji and si < len(emojis) else None
                if em is not None:
                    base = int(170 * px)
                    es = max(1, int(base * (0.5 + 0.5 * k)))
                    frame.alpha_composite(em.resize((es, es)),
                                          ((W - es) // 2, int(H * 0.36) - int(230 * px) + (base - es) // 2))
                draw_text_center(frame, visual_engine.smart_upper(st), int(H * 0.36), 118, fill=ACCENT,
                                 scale=0.6 + 0.4 * k, alpha=min(1, (t - a + 0.05) / 0.2))
            elif show_titles and st and (bi == 0 or kinds[si] == "cta"):
                y = int(H * 0.22)
                em = emojis[si] if show_emoji and si < len(emojis) else None
                if em is not None:
                    base = int(150 * px)
                    es = max(1, int(base * (0.5 + 0.5 * k)))
                    e2 = em.resize((es, es))
                    frame.alpha_composite(e2, ((W - es) // 2, y - int(190 * px) + (base - es) // 2))
                draw_text_center(frame, visual_engine.smart_upper(st), y, 84, fill=(255, 255, 255), scale=0.7 + 0.3 * k,
                                 alpha=min(1, (t - a) / 0.15))

            if caption_mode == "phrase":
                span = next((s for s in phrase_spans if s[0] <= t <= s[1] + 0.25), None)
                if span:
                    alpha = max(0.0, min(1.0, (t - span[0]) / 0.15, (span[1] + 0.25 - t) / 0.15))
                    draw_phrase_caption(frame, span[2], alpha)
            elif caption_mode == "karaoke":
                wi = next((i for i, (s0, s1) in enumerate(times) if s0 <= t < s1 + 0.08), None)
                if wi is None:
                    wi = next((i for i, (s0, _) in enumerate(times) if s0 > t), len(words)) - 1
                if 0 <= wi < len(words) and t < times[-1][1] + 0.4:
                    ch = chunks[chunk_of[wi]]
                    f = font(92, True)
                    pieces = [words[i].upper() for i in ch]
                    widths = [f.getlength(pc) for pc in pieces]
                    gap = 26
                    tw = sum(widths) + gap * (len(pieces) - 1)
                    if tw > W - 80:  # very long words: shrink
                        f = font(int(92 * (W - 80) / tw), True)
                        widths = [f.getlength(pc) for pc in pieces]
                        tw = sum(widths) + gap * (len(pieces) - 1)
                    x = (W - tw) / 2
                    cy = int(H * 0.68)
                    d = ImageDraw.Draw(frame)
                    for i, pc, wdt in zip(ch, pieces, widths):
                        active = i == wi
                        if active:
                            pop = 1 + 0.18 * max(0.0, 1 - (t - times[i][0]) / 0.12)
                            fa = font(int(f.size * pop), True)
                            wa = fa.getlength(pc)
                            d.rounded_rectangle((x - 14 - (wa - wdt) / 2, cy - 12,
                                                 x + wdt + 14 + (wa - wdt) / 2, cy + fa.size + 18),
                                                radius=18, fill=ACCENT + (235,))
                            d.text((x - (wa - wdt) / 2, cy - (fa.size - f.size) / 2), pc,
                                   font=fa, fill=(15, 15, 15), stroke_width=0)
                        else:
                            d.text((x, cy), pc, font=f, fill=(255, 255, 255),
                                   stroke_width=8, stroke_fill=(0, 0, 0))
                        x += wdt + gap

            # Progress bar
            if show_progress:
                frame.alpha_composite(bar_bg, (0, 0))
                pw = int(W * t / total)
                if pw > 0:
                    frame.alpha_composite(Image.new("RGBA", (pw, 12), ACCENT + (255,)), (0, 0))

            rgb = frame.convert("RGB")
            if fi == int(0.9 * FPS):
                rgb.save(thumb, quality=90)
            if fi % (FPS * 2) == 0 or fi == nframes - 1:  # live preview for the dashboard
                rgb.resize((W // 4, H // 4)).save(workdir / "preview.jpg", quality=80)
                ctx.preview()
            proc.stdin.write(rgb.tobytes())

            pct = int(100 * fi / nframes)
            if pct != last_pct and pct % 5 == 0:
                last_pct = pct
                ctx.progress(pct, f"rendering frame {fi}/{nframes}")
                ctx.step(f"Render {nframes} frames @ {FPS}fps", "running", f"{pct}% · frame {fi}")
        ctx.step(f"Render {nframes} frames @ {FPS}fps", "done", f"{total:.1f}s video")
        ctx.step("Encode H.264 + AAC", "running", "finalising…")
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="ignore")
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed: {err[-800:]}")
        ctx.step("Encode H.264 + AAC", "done", f"{out.stat().st_size / 1e6:.1f} MB")
        ctx.step("Thumbnail", "done" if thumb.exists() else "skipped", "frame @0.9s")
    except BrokenPipeError:
        err = proc.stderr.read().decode(errors="ignore")
        raise RuntimeError(f"ffmpeg closed the pipe: {err[-800:]}")
    finally:
        for bg in bgs:
            if isinstance(bg, VideoBG):
                bg.close()

    size_mb = out.stat().st_size / 1e6
    ctx.log(f"Rendered {W}x{H} @ {FPS}fps, {total:.1f}s, {nframes} frames, {size_mb:.1f} MB")
    render_qa(ctx, out, total)
    return {"video_path": str(out), "thumb_path": str(thumb), "duration": round(total, 2),
            "fps": FPS, "frames": nframes, "resolution": f"{W}x{H}", "size_mb": round(size_mb, 1),
            "theme": theme, "stock_photos": photos, "free_photos": free_photos, "credits": [],
            "word_timings": len(marks), "voice_engine": getattr(ctx, "voice_engine", "edge"), "plan": plan, "pacing": pacing, "engine": "pillow"}

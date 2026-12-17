"""HTML render engine: draw each reel frame in headless Chromium, encode with FFmpeg.

How it works:
1. ``reelforge/templates/reel.html`` (HTML + CSS + GSAP) is opened in Playwright's Chromium.
2. ``build(composition)`` creates every scene and puts all motion on one paused timeline.
3. For each frame Python calls ``seek(t)`` and takes a JPEG screenshot through the
   Chrome DevTools Protocol, then writes it straight into FFmpeg's stdin.
4. FFmpeg encodes each browser's frames; the parts are joined and the voice (and optional
   music) is added in one pass. Several browsers can draw different frame ranges at once.

Because the page never runs on a clock, the same composition always gives the same frames.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import math
import subprocess
import time
from pathlib import Path

import imageio_ffmpeg

TEMPLATES = Path(__file__).resolve().parent / "templates"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
JPEG_QUALITY = 92  # screenshot quality; 92 keeps text sharp before the H.264 encode


class HTMLRenderError(RuntimeError):
    pass


def available() -> tuple[bool, str]:
    """(ok, reason). Checks the Python package and the template; the browser is checked at launch."""
    if importlib.util.find_spec("playwright") is None:
        return False, "Playwright is not installed"
    for name in ("reel.html", "reel.css", "reel.js", "vendor/gsap.min.js"):
        if not (TEMPLATES / name).exists():
            return False, f"template file missing: templates/{name}"
    return True, "Playwright and templates found"


def extract_frames(video: Path, folder: Path, W: int, H: int, fps: int, count: int) -> dict:
    """Turn a background clip into numbered JPEGs the page can step through exactly."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(video),
                    "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={fps}",
                    "-frames:v", str(max(1, count)), "-q:v", "4", str(folder / "%05d.jpg")],
                   check=True, timeout=600)
    made = len(list(folder.glob("*.jpg")))
    return {"type": "frames", "prefix": folder.as_uri() + "/", "count": max(1, made), "fps": fps}


BASE_ARGS = ["--hide-scrollbars", "--force-color-profile=srgb", "--allow-file-access-from-files",
             "--disable-background-timer-throttling"]
# The graphics chip through ANGLE/Direct3D 11 (tested on this AMD Radeon: real WebGL, not software).
GPU_ARGS = ["--use-angle=d3d11", "--enable-gpu-rasterization", "--ignore-gpu-blocklist"]


def launch_args(gpu: bool) -> list[str]:
    return BASE_ARGS + (GPU_ARGS if gpu else ["--disable-gpu"])


def wants_gpu(comp: dict, mode: str = "auto") -> bool:
    """'on' always, 'off' never, 'auto' only when the reel has WebGL layers (3D, depth photos,
    GPU transitions). Plain reels keep the software path, which is proven and identical everywhere."""
    mode = (mode or "auto").lower()
    return mode == "on" or (mode == "auto" and bool(comp.get("webgl")))


def gl_windows(comp: dict) -> list[list]:
    """[[start, end, scene index, name], ...] of GPU transitions whose shader was sent."""
    gl = comp.get("gl") or {}
    have = set((gl.get("shaders") or {}))
    return [w for w in gl.get("windows") or [] if w[3] in have and w[1] > w[0]]


def _webgl_renderer(page) -> str:
    try:
        return page.evaluate("""() => { const c = document.createElement('canvas'); const g = c.getContext('webgl');
            if (!g) return ''; const i = g.getExtension('WEBGL_debug_renderer_info');
            return i ? g.getParameter(i.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER); }""") or ""
    except Exception:
        return ""


def render_workers(nframes: int, setting="auto") -> int:
    """How many browsers render at the same time.

    Measured on run 18 (Ryzen 5 7530U, 6 cores / 12 threads): one browser 14.3 frames/s,
    two 19.4, three 25.7 in total. 'auto' uses 3 on 8+ logical cores, 2 on 4-7, else 1, and
    keeps at least MIN_FRAMES_PER_WORKER frames per browser (each one takes ~3 s to start).
    """
    import os

    if str(setting).strip().lower() in ("", "auto"):
        cores = os.cpu_count() or 2
        # Run 26's composition (900 frames, GPU transitions) on 12 threads: 3 browsers 23.0 frames/s,
        # 5 browsers 28.1, 6 browsers 27.5 (with the AMD encoder); more than 5 only adds memory.
        wanted = 5 if cores >= 12 else 3 if cores >= 8 else 2 if cores >= 4 else 1
    else:
        try:
            wanted = int(setting)
        except (TypeError, ValueError):
            wanted = 1
    return max(1, min(MAX_WORKERS, wanted, nframes // MIN_FRAMES_PER_WORKER or 1))


MAX_WORKERS = 6
MIN_FRAMES_PER_WORKER = 150   # 5 s at 30 fps


def _codec_args(encoder: str, crf: int) -> list[str]:
    """FFmpeg video codec options. ``crf`` (0-51, lower = better) maps to each encoder's quality."""
    q = str(max(0, min(51, crf)))
    if encoder == "amf":     # AMD graphics (Radeon, Ryzen APUs)
        # AMF's constant QP makes bigger files than x264's CRF at the same number (run 26: 38.9 vs
        # 25.8 MB), so it gets +2/+4: about the same size and look.
        return ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp",
                "-qp_i", str(min(51, crf + 2)), "-qp_p", str(min(51, crf + 4))]
    if encoder == "nvenc":   # NVIDIA
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "constqp", "-qp", q]
    if encoder == "qsv":     # Intel Quick Sync
        return ["-c:v", "h264_qsv", "-global_quality", q]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", q]


_ENCODER_CACHE: dict[str, str] = {}
HW_ENCODERS = ("amf", "nvenc", "qsv")


def pick_encoder(setting: str = "auto") -> str:
    """'cpu' (libx264) or a hardware encoder that works on this computer.

    The browsers and the encoders share the CPU: measured on a Ryzen 5 7530U, 3 browsers gave
    19.3 frames/s, 5 browsers 20.5 and 6 browsers 18.4, because x264 took the cores the browsers
    needed. 'auto' tries the graphics chip's encoder once (a 0.3 s test clip) and remembers it.
    """
    setting = str(setting or "auto").strip().lower()
    if setting in ("cpu", "x264", "libx264", "off"):
        return "cpu"
    names = [setting] if setting in HW_ENCODERS else list(HW_ENCODERS)
    for name in names:
        if name not in _ENCODER_CACHE:
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                   "testsrc=size=1080x1920:rate=30", "-t", "0.3", "-pix_fmt", "yuv420p",
                   *_codec_args(name, 20), "-f", "null", "-"]
            try:
                ok = subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            _ENCODER_CACHE[name] = name if ok else ""
        if _ENCODER_CACHE[name]:
            return name
    return "cpu"


def _segment_encoder(out: Path, fps: int, crf: int, encoder: str = "cpu") -> subprocess.Popen:
    """Video only: JPEG screenshots in, H.264 out. The segments are joined and the audio added later."""
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps),
           "-c:v", "mjpeg", "-i", "-", "-an", *_codec_args(encoder, crf),
           "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2), str(out)]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)


def _concat_quote(path: Path) -> str:
    """A path for FFmpeg's concat list: in quotes, with any ' written as '\\''."""
    return "'" + path.resolve().as_posix().replace("'", "'\\''") + "'"


def _mux(segments: list[Path], wav: Path, music: Path | None, music_volume: float, out: Path,
         total: float) -> None:
    """Join the video segments without re-encoding and add the voice (and music)."""
    listing = out.with_name(out.stem + "_segments.txt")
    listing.write_text("".join(f"file {_concat_quote(p)}\n" for p in segments), encoding="utf-8")
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(wav)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music), "-filter_complex",
                # normalize=0: amix would otherwise halve the (already normalised) voice
                f"[2:a]volume={music_volume}[m];[1:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
                "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart",
            str(out)]
    res = subprocess.run(cmd, capture_output=True, timeout=600)
    if res.returncode != 0:
        raise HTMLRenderError(f"ffmpeg could not join the segments: {res.stderr.decode(errors='ignore')[-600:]}")
    listing.unlink(missing_ok=True)


class _Shared:
    """State the render workers share: frame counters, the first error, and the preview lock."""

    def __init__(self, workers: int):
        import threading

        self.done = [0] * workers
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.preview_new = threading.Event()
        self.failure: BaseException | None = None


def _render_range(k: int, comp: dict, frames: range, seg: Path, *, fps: int, crf: int, gpu: str, encoder: str,
                  windows: list, thumb: Path | None, thumb_frame: int, preview: Path | None,
                  shared: _Shared, report: dict) -> None:
    """One browser draws ``frames`` and encodes them to ``seg``. Every frame comes from seek(t),
    so a browser can start in the middle of the reel and still draw exactly the same picture."""
    from playwright.sync_api import sync_playwright

    W, H = int(comp["width"]), int(comp["height"])
    errors: list[str] = []
    warnings: list[str] = []
    proc = None
    use_gpu = wants_gpu(comp, gpu)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=launch_args(use_gpu))
            try:
                page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
                if use_gpu and not _webgl_renderer(page):
                    # The GPU path did not give WebGL (old driver, remote desktop...): software instead.
                    browser.close()
                    browser = pw.chromium.launch(headless=True, args=launch_args(False))
                    page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
                    use_gpu = False
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: warnings.append(m.text) if m.type in ("error", "warning") else None)
                page.goto((TEMPLATES / "reel.html").as_uri(), wait_until="load")
                page.wait_for_function("typeof gsap !== 'undefined' && typeof build === 'function'",
                                       timeout=15000)
                fonts = page.evaluate("comp => prepare(comp)", comp) or {}
                loaded = fonts.pop("__models__", None) if isinstance(fonts, dict) else None
                info = page.evaluate("comp => build(comp)", comp)
                if errors:
                    raise HTMLRenderError("template error: " + errors[0][:300])
                report.update({"info": info, "fonts": fonts, "models": loaded, "gpu": use_gpu})
                cdp = page.context.new_cdp_session(page)
                proc = _segment_encoder(seg, fps, crf, encoder)
                gl_failed = False

                def capture() -> str:
                    return cdp.send("Page.captureScreenshot",
                                    {"format": "jpeg", "quality": JPEG_QUALITY, "captureBeyondViewport": False})["data"]

                for fi in frames:
                    if shared.stop.is_set():
                        raise HTMLRenderError("stopped: another render worker failed")
                    t = fi / fps
                    page.evaluate("t => seek(t)", t)
                    win = next((w for w in windows if w[0] <= t < w[1]), None)
                    if win is not None and not gl_failed:
                        # A GPU transition needs pictures of both scenes: the page hides the new scene
                        # (from), then shows it (to), then blends them with the shader (final).
                        progress = (t - win[0]) / max(1e-3, win[1] - win[0])
                        page.evaluate("i => glLayers('from', i)", win[2])
                        a = capture()
                        page.evaluate("i => glLayers('to', i)", win[2])
                        b = capture()
                        ok = page.evaluate("a => glShow(a)", {"from": a, "to": b, "name": win[3], "progress": progress})
                        shot = capture() if ok else b
                        page.evaluate("() => glHide()")
                        if not ok:
                            gl_failed = True
                            warnings.append(f"GPU transition {win[3]} could not be drawn; using cuts instead")
                    else:
                        shot = capture()
                    data = base64.b64decode(shot)
                    try:
                        proc.stdin.write(data)
                    except BrokenPipeError as e:
                        err = proc.stderr.read().decode(errors="ignore")
                        raise HTMLRenderError(f"ffmpeg closed the pipe: {err[-500:]}") from e
                    if thumb is not None and fi == thumb_frame:
                        thumb.write_bytes(data)
                    if preview is not None and (fi % (fps * 2) == 0 or fi == frames[-1]):
                        with shared.lock:
                            _save_preview(data, preview, W, H)
                        shared.preview_new.set()
                    shared.done[k] += 1
                    if errors:
                        raise HTMLRenderError("page error while rendering: " + errors[0][:300])
                proc.stdin.close()
                err = proc.stderr.read().decode(errors="ignore")
                if proc.wait() != 0:
                    raise HTMLRenderError(f"ffmpeg failed: {err[-800:]}")
            finally:
                browser.close()
    except BaseException as e:
        if proc and proc.poll() is None:
            proc.kill()
        if proc:
            for pipe in (proc.stdin, proc.stderr):
                try:
                    if pipe and not pipe.closed:
                        pipe.close()
                except OSError:
                    pass  # the encoder is gone; its pipe can no longer flush
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
        with shared.lock:
            if shared.failure is None:
                shared.failure = e
        shared.stop.set()
    finally:
        report["warnings"] = warnings


def render(comp: dict, *, wav: Path, out: Path, total: float, fps: int, crf: int = 19,
           music: Path | None = None, music_volume: float = 0.12, thumb: Path | None = None,
           preview: Path | None = None, on_progress=None, on_preview=None, log=None, gpu: str = "auto",
           workers: int = 1, encoder: str = "cpu") -> dict:
    """Render ``comp`` to ``out``. Raises HTMLRenderError on any template or browser problem.

    ``workers`` browsers draw consecutive frame ranges at the same time (see render_workers);
    their video segments are joined without re-encoding and the audio is added in one pass.
    """
    import threading

    nframes = max(1, int(total * fps))
    workers = max(1, min(int(workers or 1), nframes))
    started = time.time()
    windows = gl_windows(comp)
    bounds = [round(k * nframes / workers) for k in range(workers + 1)]
    segments = [out.with_name(f"{out.stem}_part{k}.mp4") for k in range(workers)]
    reports: list[dict] = [{} for _ in range(workers)]
    shared = _Shared(workers)
    thumb_frame = min(nframes - 1, int(0.9 * fps))
    threads = [threading.Thread(
        target=_render_range, name=f"render-{k}", daemon=True,
        args=(k, comp, range(bounds[k], bounds[k + 1]), segments[k]),
        kwargs={"fps": fps, "crf": crf, "gpu": gpu, "encoder": encoder, "windows": windows, "thumb": thumb,
                "thumb_frame": thumb_frame, "preview": preview, "shared": shared,
                "report": reports[k]}) for k in range(workers)]
    for th in threads:
        th.start()
    logged, last_pct = False, -1
    try:
        while any(th.is_alive() for th in threads):
            time.sleep(0.25)
            if not logged and reports[0].get("info") and log:
                logged = True
                _log_page(log, comp, reports[0], nframes, fps, windows, workers)
            if shared.preview_new.is_set():
                shared.preview_new.clear()
                if on_preview:
                    on_preview()
            done = sum(shared.done)
            pct = int(100 * done / nframes)
            if on_progress and pct != last_pct and pct % 5 == 0:
                last_pct = pct
                on_progress(pct, done, nframes)
    except BaseException:
        # A callback stopped the render (the user pressed Stop): the browsers stop at their next
        # frame, close, and their half-written segments are removed.
        shared.stop.set()
        for th in threads:
            th.join(timeout=30)
        for seg in segments:
            try:
                seg.unlink(missing_ok=True)
            except OSError:
                pass  # still open by an encoder that is shutting down
        raise
    for th in threads:
        th.join()
    try:
        if shared.failure is not None:
            if isinstance(shared.failure, HTMLRenderError):
                raise shared.failure
            raise HTMLRenderError(f"{type(shared.failure).__name__}: {str(shared.failure)[:300]}") from shared.failure
        if not logged and log and reports[0].get("info"):
            _log_page(log, comp, reports[0], nframes, fps, windows, workers)
        _mux(segments, wav, music, music_volume, out, total)
    finally:
        for seg in segments:
            seg.unlink(missing_ok=True)
    if on_preview and preview is not None:
        on_preview()
    if log:
        for w in list(dict.fromkeys(w for r in reports for w in r.get("warnings", [])))[:5]:
            log(f"HTML engine console: {w[:200]}", "warn")
    seconds = time.time() - started
    return {"frames": nframes, "seconds": round(seconds, 1),
            "frames_per_second": round(nframes / max(seconds, 1e-6), 1),
            "gpu": all(r.get("gpu") for r in reports), "gl_transitions": len(windows), "workers": workers,
            "encoder": encoder}


def _log_page(log, comp: dict, report: dict, nframes: int, fps: int, windows: list, workers: int) -> None:
    info, fonts, loaded = report["info"], report.get("fonts") or {}, report.get("models")
    missing = [f for f, ok in fonts.items() if not ok]
    log(f"HTML engine: {info['scenes']} scenes on one timeline "
        f"({info['timeline']:.1f}s of animation), {nframes} frames at {fps} fps · "
        f"pack {info.get('pack')} · {info.get('plugins', 0)} GSAP plugins · "
        f"{workers} browser{'s' if workers > 1 else ''} at once")
    if fonts:
        log(f"HTML engine fonts: {', '.join(f for f, ok in fonts.items() if ok) or 'none'} loaded"
            + (f"; missing {', '.join(missing)} (run: python -m reelforge.library fetch)" if missing else ""),
            "warn" if missing else "info")
    if comp.get("webgl"):
        log(f"HTML engine WebGL: {info.get('webgl') or 'unavailable'} "
            f"({'graphics chip' if report.get('gpu') else 'software'})" + (f" · 3D models loaded: {loaded}" if loaded else ""))
    if windows:
        log(f"HTML engine: {len(windows)} GPU transition(s) "
            f"({', '.join(sorted({w[3] for w in windows}))}) · 3 screenshots per transition frame")


def _save_preview(data: bytes, path: Path, W: int, H: int) -> None:
    from PIL import Image

    try:
        Image.open(io.BytesIO(data)).resize((max(1, W // 4), max(1, H // 4))).save(path, quality=80)
    except Exception:
        pass


def frames_needed(start: float, end: float, fps: int, transition: float) -> int:
    return int(math.ceil((end - start + transition + 0.5) * fps)) + 2

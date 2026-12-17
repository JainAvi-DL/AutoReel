"""Loudness: make every reel as loud as other reels in the feed.

Run 16 measured -20.9 LUFS, about 7 dB quieter than typical short-form video (around
-14 LUFS), so viewers had to turn the volume up. This module uses FFmpeg's ``loudnorm``
filter (EBU R128) in two passes:

1. measure the voice track (integrated loudness, true peak, loudness range);
2. apply the gain needed to reach the target. When the target can be reached without the
   peaks going over ``true_peak`` the gain is one fixed amount ("linear": the voice sounds
   exactly the same, only louder). Otherwise loudnorm turns the loud peaks down gently
   ("dynamic").

LUFS = Loudness Units relative to Full Scale: a loudness measure that follows how loud
people hear speech, unlike a simple peak level.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import imageio_ffmpeg

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
DEFAULT_TARGET = -14.0     # LUFS, typical for Instagram / TikTok / YouTube Shorts
DEFAULT_TRUE_PEAK = -1.5   # dBTP, headroom so phone speakers and AAC encoding do not clip
LRA = 11                   # loudness range allowed (speech is usually 2-8 LU)


def _loudnorm_json(stderr: str) -> dict:
    """The JSON block loudnorm prints at the end of its log."""
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.S)
    if not blocks:
        raise RuntimeError("loudnorm printed no measurement")
    return json.loads(blocks[-1])


def measure(wav: Path, target: float = DEFAULT_TARGET, true_peak: float = DEFAULT_TRUE_PEAK) -> dict:
    """Integrated loudness (LUFS), true peak (dBTP), loudness range (LU) and threshold of a file."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostats", "-i", str(wav), "-af",
         f"loudnorm=I={target}:TP={true_peak}:LRA={LRA}:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=120)
    data = _loudnorm_json(proc.stderr)
    return {"lufs": float(data["input_i"]), "true_peak": float(data["input_tp"]),
            "lra": float(data["input_lra"]), "threshold": float(data["input_thresh"]),
            "offset": float(data["target_offset"])}


def normalize(wav: Path, out: Path, target: float = DEFAULT_TARGET,
              true_peak: float = DEFAULT_TRUE_PEAK) -> dict:
    """Write ``out`` at ``target`` LUFS. Returns before/after numbers and the mode used."""
    before = measure(wav, target, true_peak)
    if before["lufs"] < -70:  # silence: nothing to normalise
        out.write_bytes(wav.read_bytes())
        return {"before": before["lufs"], "after": before["lufs"], "mode": "skipped (silent)",
                "true_peak": before["true_peak"], "gain_db": 0.0}
    filt = (f"loudnorm=I={target}:TP={true_peak}:LRA={LRA}:measured_I={before['lufs']}:"
            f"measured_TP={before['true_peak']}:measured_LRA={before['lra']}:"
            f"measured_thresh={before['threshold']}:offset={before['offset']}:linear=true:print_format=json")
    proc = subprocess.run(
        [FFMPEG, "-y", "-hide_banner", "-nostats", "-i", str(wav), "-af", filt,
         "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out)],  # loudnorm works at 192 kHz inside
        capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=180)
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"loudnorm failed: {proc.stderr[-300:]}")
    second = _loudnorm_json(proc.stderr)
    return {"before": before["lufs"], "after": float(second["output_i"]),
            "true_peak": float(second["output_tp"]), "mode": second.get("normalization_type", "linear"),
            "gain_db": round(float(second["output_i"]) - before["lufs"], 1)}

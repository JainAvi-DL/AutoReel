"""Depth maps for 2.5D photo motion.

A still photo looks flat when it only zooms (Ken Burns). With a depth map (how far away each
pixel is) the browser can move near things more than far things as the "camera" drifts, so
the photo looks filmed. The depth comes from Depth Anything V2 Small (Apache-2.0), run on the
CPU with onnxruntime: about one second per photo on this laptop.

    depth_map(photo, out_png) -> out_png | None
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from PIL import Image

from . import library

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
INPUT_SIDE = 518          # the model was trained at 518 px; sides must be multiples of 14
_session: list = []


def available() -> bool:
    if library.depth_model_path() is None:
        return False
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def _model():
    if not _session:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        _session.append(ort.InferenceSession(str(library.depth_model_path()), opts,
                                             providers=["CPUExecutionProvider"]))
    return _session[0]


def _input_size(w: int, h: int) -> tuple[int, int]:
    scale = INPUT_SIDE / max(w, h)
    return (max(14, int(round(w * scale / 14)) * 14), max(14, int(round(h * scale / 14)) * 14))


def estimate(img: Image.Image) -> np.ndarray:
    """Relative depth (0 = far, 1 = near), same size as ``img``."""
    sess = _model()
    rgb = img.convert("RGB")
    iw, ih = _input_size(*rgb.size)
    x = (np.asarray(rgb.resize((iw, ih), Image.BICUBIC), dtype=np.float32) / 255.0 - MEAN) / STD
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    name = sess.get_inputs()[0].name
    out = sess.run(None, {name: x})[0]
    d = np.squeeze(out).astype(np.float32)        # inverse depth: larger = nearer
    lo, hi = np.percentile(d, 2), np.percentile(d, 98)
    d = np.clip((d - lo) / max(hi - lo, 1e-6), 0, 1)
    return np.asarray(Image.fromarray((d * 255).astype(np.uint8)).resize(rgb.size, Image.BILINEAR),
                      dtype=np.float32) / 255.0


def depth_map(photo: Path, out: Path, cache: Path | None = None) -> Path | None:
    """Write a greyscale depth PNG (white = near) for ``photo``. None if the model is missing."""
    if not available():
        return None
    key = hashlib.md5(photo.read_bytes()).hexdigest()[:16]
    cached = (cache / f"depth_{key}.png") if cache else None
    if cached is not None and cached.exists():
        out.write_bytes(cached.read_bytes())
        return out
    with Image.open(photo) as im:
        im.thumbnail((1280, 1280))
        d = estimate(im)
    img = Image.fromarray((d * 255).astype(np.uint8), "L")
    img.save(out)
    if cached is not None:
        img.save(cached)
    return out

"""The on-screen presenter: an Open Peeps character (CC0, Pablo Stanley) that lip-syncs.

Open Peeps comes as parts: a body, 48 hair styles, 30 faces. The presenter is built once per
reel from the topic (same topic, same person): a hair style, skin tone and glasses, with the
clothes in the style pack's colour. Lip-sync needs no AI: the voice track's loudness is
measured for every video frame, and each frame shows a closed or an open mouth. The eyes
blink every few seconds while the mouth is closed.

    presenter_spec(voice_wav, fps, duration, seed_text, colours) -> dict | None
"""
from __future__ import annotations

import hashlib
import wave
from pathlib import Path

import numpy as np

from . import library

# Hair styles that read well small (no masks or cyclops faces), and natural skin tones.
HAIR = ["afro", "bangs", "bun", "buns", "cornrows", "dreads1", "flatTop", "grayShort", "hijab", "long",
        "longCurly", "medium1", "medium2", "mediumBangs", "mediumStraight", "noHair2", "pomp", "shaved2",
        "short1", "short2", "short3", "short4", "short5", "twists", "twists2", "turban"]
SKIN = ["#694d3d", "#ae5d29", "#d08b5b", "#edb98a", "#ffdbb4", "#c58c5f"]
HAIR_COLOUR = ["#2c1b18", "#4a312c", "#724133", "#a55728", "#0e0e0e"]
FACES = {"closed": "smile", "open": "explaining", "blink": "eyesClosed"}


def _seed(text: str) -> int:
    return int(hashlib.md5(text.encode("utf-8")).hexdigest()[:8], 16)


def mouth_track(wav: Path, fps: int, duration: float) -> str:
    """One character per video frame: '0' mouth closed, '1' open. Loud speech opens the mouth."""
    try:
        with wave.open(str(wav)) as w:
            sr, ch = w.getframerate(), w.getnchannels()
            if w.getsampwidth() != 2:  # the voice is always 16-bit; anything else: mouth stays closed
                return "0" * int(duration * fps)
            audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, ch)
    except (OSError, wave.Error, EOFError):
        return ""
    mono = audio.astype(np.float32).mean(axis=1) / 32768.0
    n = int(duration * fps)
    hop = sr / fps

    def level(k: int) -> float:
        seg = mono[int(k * hop): int((k + 1) * hop)]
        return float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0

    rms = np.array([level(k) for k in range(n)])
    voiced = rms[rms > 0.01]
    if not len(voiced):
        return "0" * n
    threshold = max(0.015, 0.55 * float(np.median(voiced)))
    states = (rms > threshold).astype(int)
    # Hold every change for at least 2 frames, so the mouth never flickers.
    for k in range(1, n - 1):
        if states[k] != states[k - 1] and states[k + 1] != states[k]:
            states[k] = states[k - 1]
    return "".join(str(s) for s in states)


def blink_frames(fps: int, duration: float, mouth: str, seed: int) -> list[int]:
    """Frames where the eyes are closed: a 3-frame blink every 3-5 s, only with the mouth shut."""
    rng = np.random.default_rng(seed)
    out, t = [], 1.5
    while t < duration - 0.5:
        k = int(t * fps)
        if all(mouth[j:j + 1] in ("0", "") for j in range(k, k + 3)):
            out += [k, k + 1, k + 2]
        t += float(rng.uniform(3.0, 5.0))
    return out


def presenter_spec(wav: Path, fps: int, duration: float, seed_text: str, clothing: str,
                   side: str = "right") -> dict | None:
    """Everything reel.js needs to draw the presenter, or None if Open Peeps is not downloaded."""
    parts = library.peeps()
    if not parts or not parts.get("face"):
        return None
    seed = _seed(seed_text)
    hair = [h for h in HAIR if h in parts["head"]] or list(parts["head"])
    head = hair[seed % len(hair)]
    skin = SKIN[(seed >> 5) % len(SKIN)]
    hair_colour = HAIR_COLOUR[(seed >> 9) % len(HAIR_COLOUR)]
    glasses = ["glasses", "glasses2", ""][(seed >> 13) % 3]

    def paint(svg: str) -> str:
        return (svg.replace("__SKIN__", skin).replace("__CLOTHING__", clothing)
                .replace("__HEADCONTRAST__", hair_colour))

    tf = parts["transforms"]
    body = paint(parts["base"]) + f'<g transform="{tf["head"]}">{paint(parts["head"][head])}</g>'
    if glasses and glasses in parts.get("accessories", {}):
        accessory = f'<g transform="{tf["accessories"]}">{paint(parts["accessories"][glasses])}</g>'
    else:
        accessory = ""
    faces = {state: f'<g transform="{tf["face"]}">{paint(parts["face"][name])}</g>'
             for state, name in FACES.items() if name in parts["face"]}
    if "closed" not in faces or "open" not in faces:
        return None
    mouth = mouth_track(wav, fps, duration)
    return {"viewBox": parts.get("viewBox", "0 0 704 704"), "body": body, "accessory": accessory,
            "faces": faces, "mouth": mouth, "blinks": blink_frames(fps, duration, mouth, seed), "fps": fps,
            "side": side, "look": {"hair": head, "skin": skin, "glasses": glasses or "none"},
            "credit": "Open Peeps by Pablo Stanley (CC0)"}

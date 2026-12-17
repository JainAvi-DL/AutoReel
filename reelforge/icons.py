"""Find a fitting icon for a word, from the free Lucide (ISC) and Tabler (MIT) sets.

Icons are matched by name and tags. The SVG drawing comes only from our local library files,
so nothing from the internet is ever injected into the page.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from . import factcheck, library

# Words that look like content but would pick a misleading icon.
SKIP = {"thing", "way", "people", "time", "data", "system", "part", "fact", "idea", "key", "real",
        "number", "result", "point", "case", "level", "type", "kind", "value", "work", "use",
        # keyboard-key icons: "Nuclear OPTION" showed the Mac ⌥ key in run 18
        "option", "options", "command", "shift", "alt", "control", "return", "enter", "tab", "escape",
        "delete", "home", "end", "space"}

# A title that says something is missing or broken must not show a tick: run 18 put a ✓ on
# "MISSING INTEGRITY CHECK". These words flip the icon to its negative form.
NEGATION = {"missing", "no", "not", "without", "lack", "lacks", "lost", "broken", "fail", "fails",
            "failed", "failure", "never", "cannot", "can't", "nahi", "nahin", "bina", "gayab",
            "fake", "myth", "wrong", "galat", "off", "error", "errors"}
NEGATIVE_ICONS = {  # keyword -> icon for its negated meaning
    "check": "circle-x", "integrity": "shield-x", "security": "shield-x", "safety": "shield-x",
    "safe": "shield-x", "privacy": "shield-x", "verify": "circle-x", "test": "circle-x", "proof": "circle-x",
    "encryption": "lock-open", "lock": "lock-open", "password": "lock-open", "network": "wifi-off",
    "internet": "wifi-off", "signal": "wifi-off", "battery": "battery-warning", "power": "power-off",
    "camera": "camera-off", "video": "video-off", "sound": "volume-x", "voice": "mic-off", "eye": "eye-off",
    "vision": "eye-off", "money": "circle-x", "ready": "circle-x", "trust": "shield-x", "accuracy": "target",
}


@lru_cache(maxsize=1)
def _index() -> tuple[list[dict], dict[str, list[int]], dict[str, list[int]]]:
    """(icons, by exact name/word, by tag stem). Lucide first, so it wins ties."""
    icons: list[dict] = []
    for set_id in ("lucide", "tabler"):
        path = library.LIBRARY / "icons" / f"{set_id}.json"
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for icon in data.get("icons", []):
            icons.append({"set": set_id, "name": icon["n"], "tags": icon.get("t", []), "svg": icon["s"]})
    by_name: dict[str, list[int]] = {}
    by_tag: dict[str, list[int]] = {}
    for i, icon in enumerate(icons):
        parts = icon["name"].split("-")
        by_name.setdefault(icon["name"], []).append(i)
        if parts:
            by_name.setdefault(parts[0], []).append(i)
        for tag in icon["tags"]:
            for word in str(tag).lower().split():
                by_tag.setdefault(factcheck.stem(word), []).append(i)
    return icons, by_name, by_tag


# Hand-checked word -> icon names (first one that exists wins). Covers frequent tech/science words
# whose literal icon name does not exist or whose tags point at the wrong picture.
SYNONYMS = {
    "privacy": ["shield-lock", "lock"], "security": ["shield-check"], "hack": ["bug"], "hacker": ["skull"],
    "attack": ["swords"], "virus": ["bug"], "password": ["key-round"], "secret": ["eye-off"],
    "money": ["banknote"], "payment": ["credit-card"], "pay": ["credit-card"], "price": ["tag"],
    "cost": ["receipt"], "bank": ["landmark"], "sponsor": ["heart-handshake"], "fund": ["hand-coins"],
    "market": ["trending-up"], "growth": ["trending-up"], "fall": ["trending-down"], "drop": ["trending-down"],
    "speed": ["gauge"], "fast": ["zap"], "faster": ["zap"], "slow": ["snail"], "time": ["timer"],
    "experiment": ["flask-conical"], "science": ["flask-conical"], "lab": ["flask-conical"],
    "calculation": ["calculator"], "calculations": ["calculator"], "math": ["sigma"], "formula": ["sigma"],
    "gravity": ["orbit"], "relativity": ["atom"], "physics": ["atom"], "einstein": ["atom"], "atom": ["atom"],
    "quantum": ["atom"], "planet": ["orbit"], "space": ["rocket"], "star": ["star"], "universe": ["sparkles"],
    "gps": ["map-pin"], "location": ["map-pin"], "map": ["map"], "satellite": ["satellite"],
    "signal": ["radio-tower"], "network": ["network"], "internet": ["globe"], "web": ["globe"],
    "sensor": ["radar"], "vibration": ["vibrate"], "motion": ["move"], "accelerometer": ["vibrate"],
    "chip": ["cpu"], "processor": ["cpu"], "cpu": ["cpu"], "memory": ["memory-stick"], "storage": ["hard-drive"],
    "ai": ["brain-circuit"], "model": ["brain-circuit"], "llm": ["brain-circuit"], "neural": ["brain-circuit"],
    "robot": ["bot"], "agent": ["bot"], "data": ["database"], "cloud": ["cloud"], "code": ["code"],
    "python": ["brand-python"], "github": ["brand-github"], "javascript": ["brand-javascript"],
    "linux": ["brand-ubuntu"], "android": ["brand-android"], "apple": ["brand-apple"], "google": ["brand-google"],
    "windows": ["brand-windows"], "youtube": ["brand-youtube"], "instagram": ["brand-instagram"],
    "whatsapp": ["brand-whatsapp"], "openai": ["brand-openai"],
    "phone": ["smartphone"], "smartphone": ["smartphone"], "mobile": ["smartphone"], "screen": ["monitor"],
    "app": ["app-window"], "user": ["user"], "users": ["users"], "people": ["users"],
    "energy": ["zap"], "power": ["plug-zap"], "electricity": ["zap"], "charge": ["battery-charging"],
    "charging": ["battery-charging"], "heat": ["flame"], "fire": ["flame"], "cold": ["snowflake"],
    "winter": ["snowflake"], "temperature": ["thermometer"], "solar": ["sun"], "wind": ["wind"],
    "water": ["droplet"], "ocean": ["waves"], "earthquake": ["activity"], "volcano": ["mountain"],
    "plant": ["sprout"], "tree": ["tree-pine"], "animal": ["paw-print"], "dna": ["dna"], "gene": ["dna"],
    "health": ["heart-pulse"], "heart": ["heart-pulse"], "doctor": ["stethoscope"], "medicine": ["pill"],
    "brain": ["brain"], "sleep": ["moon"], "eye": ["eye"], "vision": ["eye"], "voice": ["mic"],
    "sound": ["volume-2"], "music": ["music"], "video": ["video"], "camera": ["camera"], "photo": ["image"],
    "light": ["lightbulb"], "idea": ["lightbulb"], "question": ["circle-help"], "warning": ["triangle-alert"],
    "danger": ["siren"], "law": ["scale"], "court": ["gavel"], "police": ["shield"], "school": ["graduation-cap"],
    "learn": ["graduation-cap"], "book": ["book-open"], "news": ["newspaper"], "chat": ["message-circle"],
    "message": ["message-circle"], "email": ["mail"], "search": ["search"], "share": ["share-2"],
    "car": ["car"], "electric": ["zap"], "train": ["train-front"], "plane": ["plane"], "ship": ["ship"],
    "factory": ["factory"], "game": ["gamepad-2"], "gaming": ["gamepad-2"], "hole": ["circle-dot"],
    "dig": ["shovel"], "deep": ["arrow-down-to-line"], "earth": ["earth"], "world": ["globe"],
    "typing": ["keyboard"], "key": ["key-round"], "keystroke": ["keyboard"], "file": ["file"],
    "download": ["download"], "upload": ["upload"], "lock": ["lock"], "clock": ["clock"],
    "error": ["triangle-alert"], "mistake": ["circle-x"], "wrong": ["circle-x"], "fail": ["circle-x"],
    "proof": ["badge-check"], "proven": ["badge-check"], "theory": ["book-open"],
    "nuclear": ["radiation"], "radiation": ["radiation"], "disclosure": ["megaphone"], "announce": ["megaphone"],
    "integrity": ["shield-check"], "encryption": ["lock"], "vulnerability": ["bug"], "exploit": ["bug"],
    "fine": ["gavel"], "penalty": ["gavel"], "lawsuit": ["gavel"], "report": ["file-text"],
    "benchmark": ["gauge"], "scan": ["scan"], "radiology": ["scan"], "radiologist": ["stethoscope"],
    "driving": ["car"], "crypto": ["bitcoin"], "bitcoin": ["bitcoin"], "debt": ["hand-coins"],
    "prediction": ["sparkles"], "hype": ["megaphone"], "myth": ["circle-help"],
    # "1962: 7.4°C RECORD" got Tabler's record-mail (a voicemail tape) in run 23
    "record": ["trophy"], "records": ["trophy"], "historical": ["history"], "history": ["history"],
}


def named(name: str) -> dict | None:
    """One icon by its exact name (Lucide first), e.g. 'heart' for the comment card."""
    icons, by_name, _ = _index()
    i = _named(name, icons, by_name) if icons else None
    if i is None:
        return None
    icon = icons[i]
    return {"set": icon["set"], "name": icon["name"], "svg": icon["svg"]}


def negated(text: str) -> str | None:
    """The word that makes a title negative ("MISSING integrity check", "AI ready nahi"), or None."""
    for word in re.findall(r"[A-Za-z][A-Za-z']*", text or ""):
        if word.lower() in NEGATION:
            return word
    return None


def negative(word: str) -> dict | None:
    """The icon for a negated keyword: shield-x for "no security", circle-x for "missing check"."""
    icons, by_name, _ = _index()
    if not icons:
        return None
    name = NEGATIVE_ICONS.get((word or "").lower(), "triangle-alert")
    i = _named(name, icons, by_name)
    if i is None:
        i = _named("triangle-alert", icons, by_name)
    if i is None:
        return None
    icon = icons[i]
    return {"set": icon["set"], "name": icon["name"], "svg": icon["svg"], "score": 95, "word": word}


def available() -> bool:
    return bool(_index()[0])


def _named(name: str, icons: list[dict], by_name: dict) -> int | None:
    hits = [i for i in by_name.get(name, []) if icons[i]["name"] == name]
    return min(hits, key=lambda i: icons[i]["set"] != "lucide") if hits else None


def match(word: str, min_score: int = 80) -> dict | None:
    """Best icon for one word.

    Order and points: hand-checked synonym 95 (checked first), exact icon name 100, brand
    icon 95, word is part of a simple icon name 85, tag only 55. Below ``min_score``
    (default 80) no icon is returned: a wrong picture is worse than no picture.
    """
    w = (word or "").lower().strip()
    if len(w) < 2 or w in SKIP or w in factcheck.STOP:
        return None
    icons, by_name, by_tag = _index()
    if not icons:
        return None
    singular = w[:-1] if w.endswith("s") and len(w) > 3 else w
    found: tuple[int, int] | None = None
    # Hand-checked synonyms come first: they also fix exact names that show the wrong thing
    # (Lucide's "phone" is a telephone handset; a reel about phones means a smartphone).
    for name in SYNONYMS.get(w, []) + SYNONYMS.get(singular, []):
        i = _named(name, icons, by_name)
        if i is not None:
            found = (95, i)
            break
    if found is None:
        for name in (w, singular):
            i = _named(name, icons, by_name)
            if i is not None:
                found = (100, i)
                break
    if found is None:
        i = _named(f"brand-{singular}", icons, by_name)
        if i is not None:
            found = (95, i)
    if found is None:
        # "error" -> "error-404" showed a big 404 for "10 km error": names with digits are too specific.
        parts = [i for i in by_name.get(singular, []) if len(icons[i]["name"].split("-")) <= 2
                 and not re.search(r"\d", icons[i]["name"])
                 and not any(bad in icons[i]["name"] for bad in ("-off", "-x", "-minus", "-slash"))]
        if parts:
            found = (85, min(parts, key=lambda i: (len(icons[i]["name"]), icons[i]["set"] != "lucide")))
    if found is None and min_score <= 55:
        tagged = by_tag.get(factcheck.stem(w), [])
        if tagged:
            found = (55, min(tagged, key=lambda i: (icons[i]["set"] != "lucide", len(icons[i]["name"]))))
    if found is None or found[0] < min_score:
        return None
    pts, i = found
    icon = icons[i]
    return {"set": icon["set"], "name": icon["name"], "svg": icon["svg"], "score": pts, "word": w}


def for_text(text: str, limit: int = 3, min_score: int = 80) -> list[dict]:
    """Icons for the most specific words of a text, without duplicates."""
    out, seen = [], set()
    for word in factcheck.terms(text):
        icon = match(word, min_score)
        if icon and icon["name"] not in seen:
            seen.add(icon["name"])
            out.append(icon)
        if len(out) >= limit:
            break
    return out

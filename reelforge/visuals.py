"""Visual planner, supervisor and native renderers.

The planner decides what each scene should show before anything is drawn. It uses
hard data/licence checks, a weighted score, and a small set of deterministic visual
renderers. Optional Manim rendering is used only when explicitly enabled and installed.
"""
from __future__ import annotations

import importlib.util
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageStat

from . import config, decisions, factcheck
from . import icons as icon_lib

# What the script writer may ask for (scene["visual"]) and the planner kinds it maps to.
BRIEF_KINDS = {
    "number": ("number_card",),
    "comparison": ("bar_chart", "table", "line_chart", "versus"),
    "timeline": ("timeline",),
    "process": ("process",),
    "terminal": ("terminal",),
    "dialogue": ("dialogue",),
    "concept": ("concept", "headline"),
}
BRIEF_BONUS = 12          # score points added to candidates that match the writer's brief
MIN_FACT_MATCH = 0.12     # below this, a research fact is not about the scene
MIN_ALTERNATE_SCORE = 55  # a second visual must be at least this good to be used for beat 2

FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
_font_cache: dict[int, ImageFont.FreeTypeFont] = {}

UNIT = (r"%|×|x|μs/day|μs|ms|ns|km/h|km|kg|cm|mm|meters?|metres?|years?|days?|hours?|"
        r"minutes?|seconds?|watts?|W|GB/s|MB/s|GB|MB|TB|°C|m|s")
NUMBER_RE = re.compile(rf"(?<![\w.])(\d+(?:\.\d+)?)\s*({UNIT})?(?![A-Za-z])", re.I)
COMPARE_RE = re.compile(
    rf"([A-Za-z][A-Za-z0-9 _-]{{1,30}}?)\s*"
    rf"(?:lasts?|costs?|uses?|draws?|has|have|is|are|=|:)?\s*"
    rf"(\d+(?:\.\d+)?)\s*({UNIT})(?![A-Za-z])", re.I)
COMMAND_RE = re.compile(
    r"(?:^|\s)((?:python|pip|npm|npx|git|curl|wget|sudo|cd|ipconfig|ollama|ffmpeg|docker)\s+[^\n]{2,90})",
    re.I)
MATH_MARKERS = (
    "equation", "theorem", "geometry", "matrix", "algorithm", "neural network", "function",
    "graph", "relativity", "derivative", "integral", "probability", "sorting", "pathfinding",
)


def _font(size: int) -> ImageFont.FreeTypeFont:
    size = max(8, int(size))
    if size not in _font_cache:
        for path in FONT_CANDIDATES:
            if Path(path).exists():
                _font_cache[size] = ImageFont.truetype(path, size)
                break
        else:
            _font_cache[size] = ImageFont.load_default(size)
    return _font_cache[size]


def _wrap(text: str, font: ImageFont.FreeTypeFont, max_width: int, max_lines: int = 3) -> list[str]:
    words, lines, current = str(text).split(), [], ""
    for word in words:
        trial = (current + " " + word).strip()
        if not current or font.getlength(trial) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,") + "…"
    return lines


def _text(draw, lines, cx, y, font, fill, spacing=1.15):
    for line in lines:
        draw.text((cx, y), line, font=font, fill=fill, anchor="ma")
        y += int(font.size * spacing)


def _panel(W, H, colors, accent):
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    scale = W / 1080
    box = (int(50 * scale), int(H * 0.28), W - int(50 * scale), int(H * 0.64))
    d.rounded_rectangle(box, radius=int(28 * scale), fill=(7, 11, 22, 220),
                        outline=tuple(colors[0]) + (200,), width=max(2, int(3 * scale)))
    d.rectangle((box[0], box[1], box[2], box[1] + int(8 * scale)), fill=tuple(accent) + (255,))
    return overlay, d, box


def _source_footer(d, box, entry, scale):
    source = entry.get("source_title") or entry.get("source") or ""
    if not source:
        return
    f = _font(int(20 * scale))
    text = "Source: " + str(source)[:80]
    d.text((box[0] + int(20 * scale), box[3] - int(34 * scale)), text, font=f,
           fill=(180, 190, 210, 255))


def _canonical_unit(unit: str) -> str:
    u = (unit or "").lower()
    if u in ("hour", "hours", "h"):
        return "hours"
    if u in ("day", "days"):
        return "days"
    if u in ("year", "years"):
        return "years"
    if u in ("meter", "meters", "metre", "metres", "m"):
        return "m"
    if u in ("watt", "watts", "w"):
        return "W"
    if u in ("second", "seconds", "s"):
        return "s"
    if u in ("minute", "minutes"):
        return "minutes"
    return u


def _clean_label(label: str) -> str:
    label = re.sub(r"\b(lasts?|costs?|uses?|draws?|has|have|is|are|with|at|about|only|the|and)\b\s*$",
                   "", label.strip(), flags=re.I).strip(" -_:")
    words = label.split()
    return " ".join(words[-3:]) if len(words) > 3 else label


def extract_comparisons(text: str) -> list[dict]:
    """Extract labelled values only when they share a unit."""
    points = []
    for sentence in re.split(r"[.;\n]", text):
        for match in COMPARE_RE.finditer(sentence):
            label = _clean_label(match.group(1))
            if len(label) < 2 or label.lower() in {"the", "and", "with"}:
                continue
            points.append({
                "label": label[:40],
                "value": match.group(2),
                "unit": _canonical_unit(match.group(3)),
            })
    if len(points) < 2:
        return []
    groups: dict[str, list[dict]] = {}
    for point in points:
        groups.setdefault(point["unit"], []).append(point)
    unit, best = max(groups.items(), key=lambda item: len(item[1]))
    if len(best) < 2:
        return []
    seen, unique = set(), []
    for point in best:
        key = (point["label"].lower(), point["value"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(point)
    return unique[:5] if len(unique) >= 2 else []


def extract_number(text: str) -> dict | None:
    """The most showable number in the text, after the sanity filter in ``factcheck``."""
    number = factcheck.best_number(text)
    if not number:
        return None
    return _number_data(number)


def _number_data(number: dict) -> dict:
    return {"value": number["value"], "unit": number["unit"], "currency": number["currency"],
            "label": number["label"] or "Key number"}


def spoken_numbers(scene: dict) -> list[str]:
    """Numbers the viewer hears or reads in a scene (not small counts below 10)."""
    text = f"{scene.get('narration', '')} {scene.get('on_screen_text', '')}"
    return [n for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text) if (_as_float(n) or 0) >= 10 or "." in n]


def unit_said(unit: str, scene: dict) -> bool:
    """Is the number's unit in the scene too? "40 MB CPU" is not "40% smaller installers"."""
    if not unit:
        return True
    text = f"{scene.get('narration', '')} {scene.get('on_screen_text', '')}".lower()
    if unit == "%" or unit.lower() in ("percent", "per cent"):
        return "%" in text or "percent" in text or "per cent" in text or "pratishat" in text
    return unit.lower() in text


def scene_number(text: str, scene: dict) -> dict | None:
    """The number for a scene's number card: one the voice says, with its unit, if the fact has it.

    Run 25 said "300 terabytes" with a card of "256 million rows" from the same fact: the
    sentence had both, and the card took the one that scores higher on screen. Run 26's
    re-render said "40 MB CPU" and the card showed "40% smaller installers" (same value).
    """
    said = [n for n in factcheck.numbers(text) if n["score"] >= 0.5 and said_in_scene(n["value"], scene)
            and unit_said(n["unit"], scene)]
    if said:
        return _number_data(said[0])
    return extract_number(text)


def extract_timeline(text: str) -> list[dict]:
    events = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        year = re.search(r"\b(19|20)\d{2}\b", sentence)
        if not year:
            continue
        event = re.sub(r"\b(19|20)\d{2}\b", "", sentence).strip(" -–—,.")
        if len(event.split()) >= 3:
            events.append({"year": year.group(0), "event": " ".join(event.split()[:10])})
    dedup = {event["year"]: event for event in events}
    return [dedup[year] for year in sorted(dedup)][:5]


def extract_command(text: str) -> list[str]:
    commands = []
    for line in text.splitlines():
        line = line.strip().lstrip("$ ")
        if COMMAND_RE.search(line):
            commands.append(line[:110])
    return commands[:4]


def extract_steps(text: str) -> list[str]:
    if "->" in text or "→" in text:
        parts = re.split(r"\s*(?:->|→)\s*", text)
    else:
        parts = re.split(r"(?i)\b(?:first|then|next|after that|finally)\b[:,]?\s*", text)
    return [p.strip(" .;") for p in parts if len(p.strip().split()) >= 2][:5]


# "X ..., lekin Y ..." / "X, but Y" / "X, whereas Y": two sides of one sentence.
CONTRAST = r"lekin|magar|jabki|but|whereas|however|versus|vs\.?"
# Words that link cause and effect or steps: enough on their own to make a step diagram.
STRONG_LINKS = r"phir|fir|isliye|jisse|jis se|taaki|then|so that|therefore|as a result|which means|leads? to"
# Weaker links ("and", "when"): only used when the script writer asked for a process.
WEAK_LINKS = r"aur|and"
PLACE_WORDS = {"mein", "me", "in", "on", "par", "pe", "at"}


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]


def side_title(side: str) -> str:
    """A short label for one side: "Lab mein result..." -> "Lab", "In the lab the TV..." -> "lab"."""
    words = side.split()
    low = [re.sub(r"[^\w-]", "", w.lower()) for w in words]
    for k, w in enumerate(low[:5]):
        if w in PLACE_WORDS:
            if k == 0:  # "in the lab ...": the place comes after the word
                rest = [x for x in factcheck.terms(" ".join(words[1:4]), generic=False)]
                return rest[0] if rest else ""
            return " ".join(words[max(0, k - 3):k]).strip(" ,.'\"")
    terms = factcheck.terms(side, generic=False)
    return " ".join(terms[:2])


def extract_versus(text: str) -> dict | None:
    """Two sides of a contrast in one sentence, for a "versus" card (no numbers needed)."""
    for sentence in _sentences(text):
        parts = re.split(rf"\s*[,;]?\s*\b(?:{CONTRAST})\b[,:]?\s*", sentence, maxsplit=1, flags=re.I)
        if len(parts) != 2:
            continue
        left, right = (p.strip(" .,;:!?") for p in parts)
        if not (2 <= len(left.split()) <= 16 and 2 <= len(right.split()) <= 16):
            continue
        lt, rt = side_title(left), side_title(right)
        if lt and rt and lt.lower() != rt.lower():
            return {"left": {"title": lt, "text": left}, "right": {"title": rt, "text": right}}
    return None


def extract_chain(text: str, strong_only: bool = True) -> list[str]:
    """Steps of a cause-and-effect sentence, in English or Hinglish.

    Run 16, scene 3: "HDR window tests ke waqt, TV ko pata chal jaata hai aur brightness boost
    kar deta hai." -> ["HDR window tests ke waqt", "TV ko pata chal jaata hai",
    "brightness boost kar deta hai"] (the writer asked for a process diagram).
    """
    links = STRONG_LINKS + ("" if strong_only else "|" + WEAK_LINKS)
    best: list[str] = []
    for sentence in _sentences(text):
        # ", so ..." links cause and effect; a bare "so" ("so fast") does not.
        if not re.search(rf"\b(?:{links})\b|,\s*so\b", sentence, re.I):
            continue
        parts = re.split(rf",\s*|\s+\b(?:{links})\b\s+", sentence, flags=re.I)
        parts = [re.sub(rf"^(?:so|toh|to|aur|and|then|phir)\s+", "", p.strip(), flags=re.I) for p in parts]
        steps = [p.strip(" .;:!?") for p in parts if len(p.strip().split()) >= 2]
        if 2 <= len(steps) <= 4 and len(steps) > len(best):
            best = steps
    return best


CAUSE_WORDS = r"because|kyuki|kyunki|kyonki|isliye|therefore|so that|taaki|jisse|jis se|as a result|leads? to|causes?|results? in|means?"
MAX_STEP_WORDS = 12  # longer "steps" are whole sentences in small print (run 17)


def chain_title(text: str) -> str:
    """'WHY' for a reason or cause-and-effect, 'HOW IT WORKS' for a sequence of steps.
    Run 17 titled an argument ("...unenforceable because...") HOW IT WORKS."""
    return "WHY" if re.search(rf"\b(?:{CAUSE_WORDS})\b|,\s*so\b", text or "", re.I) else "HOW IT WORKS"


def manim_available() -> bool:
    return shutil.which("manim") is not None and importlib.util.find_spec("manim") is not None


def motion_canvas_available() -> bool:
    return False  # A separate Node/Revideo project is required; not bundled.


def load_assets(cfg: dict) -> list[dict]:
    if not cfg.get("visuals", {}).get("local_assets", True):
        return []
    folder = config.ASSETS / "visuals"
    manifest = folder / "manifest.json"
    if not manifest.exists():
        return []
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8")).get("assets", [])
    except Exception:
        return []
    assets = []
    for entry in entries:
        rel = entry.get("file", "")
        path = (folder / rel).resolve()
        if not rel or folder.resolve() not in path.parents or not path.exists():
            continue
        if not entry.get("license") or not entry.get("source"):
            continue
        assets.append({**entry, "path": path})
    return assets


def _asset_match(assets: list[dict], text: str) -> dict | None:
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    best, best_score = None, 0
    for asset in assets:
        tags = set(str(t).lower() for t in asset.get("tags", []))
        score = len(words & tags)
        if score > best_score:
            best, best_score = asset, score
    return best


def _candidate(kind, renderer, label, data, fact, source, source_title, scores, **extra):
    valid = scores.get("data_fit", 0) > 0
    return {
        "kind": kind, "renderer": renderer, "label": label, "data": data,
        "fact": fact, "source": source, "source_title": source_title,
        "scores": scores, "valid": valid, **extra,
    }


SCORE_WEIGHTS = {"data_fit": 0.30, "explanatory": 0.25, "clarity": 0.15,
                 "motion": 0.10, "readiness": 0.05, "cost": 0.05, "variety": 0.10}


def _variety(kind: str, previous_kind: str | None, used: dict | None) -> float:
    """1.0 = new in this reel; 0.3 = same as the previous scene; 0.0 = already used twice."""
    if kind in ("asset",):
        return 1.0
    if kind == previous_kind:
        return 0.3
    return 0.0 if (used or {}).get(kind, 0) >= 2 else 1.0


def _breakdown(candidate: dict, previous_kind: str | None, used: dict | None = None) -> tuple[float, list[dict]]:
    """Points for one visual option, criterion by criterion (each 0-100 x weight)."""
    s = candidate["scores"]
    values = {**{k: s.get(k, 0) for k in SCORE_WEIGHTS if k != "variety"},
              "variety": _variety(candidate["kind"], previous_kind, used)}
    return decisions.parts(**{k: (100 * values[k], w) for k, w in SCORE_WEIGHTS.items()})


def _score(candidate: dict, previous_kind: str | None, used: dict | None = None) -> float:
    total, breakdown = _breakdown(candidate, previous_kind, used)
    candidate["breakdown"] = breakdown
    return total


def _candidates(topic, scene, fact, fact_obj, stock, assets, cfg, previous_kind, used=None, media=None):
    text = fact
    base = {"fact": fact, "source": fact_obj.get("source", "") if fact_obj else "",
            "source_title": fact_obj.get("source_title", "") if fact_obj else ""}
    candidates = []

    if stock:
        candidates.append(_candidate(
            "asset", "asset", "Stock media", None, fact, base["source"], base["source_title"],
            {"data_fit": 0.6, "explanatory": 0.55, "clarity": 0.9, "motion": 0.8,
             "readiness": 1, "cost": 1}))

    number = scene_number(text, scene)
    if number:
        candidates.append(_candidate(
            "number_card", "native", "Key number", number, fact, base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.7, "clarity": 0.95, "motion": 0.65,
             "readiness": 1, "cost": 1}))

    points = extract_comparisons(text)
    if len(points) >= 2:
        data = {"title": scene.get("on_screen_text") or "Comparison", "points": points}
        candidates.append(_candidate(
            "bar_chart", "native", "Animated comparison chart", data, fact,
            base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.95, "clarity": 0.85, "motion": 0.9,
             "readiness": 1, "cost": 1}))
        candidates.append(_candidate(
            "table", "native", "Comparison table", data, fact, base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.85, "clarity": 0.8, "motion": 0.65,
             "readiness": 1, "cost": 1}))
        if len(points) >= 3:
            candidates.append(_candidate(
                "line_chart", "native", "Line chart", data, fact, base["source"], base["source_title"],
                {"data_fit": 1, "explanatory": 0.75, "clarity": 0.75, "motion": 0.85,
                 "readiness": 1, "cost": 1}))

    events = extract_timeline(text)
    if len(events) >= 2:
        candidates.append(_candidate(
            "timeline", "native", "Timeline", {"events": events}, fact,
            base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.9, "clarity": 0.8, "motion": 0.8,
             "readiness": 1, "cost": 1}))

    commands = extract_command(text)
    if commands:
        candidates.append(_candidate(
            "terminal", "native", "Terminal demo", {"lines": commands}, fact,
            base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.95, "clarity": 0.85, "motion": 0.85,
             "readiness": 1, "cost": 1}))

    steps = extract_steps(text)
    steps_title = "HOW IT WORKS"
    if len(steps) < 2:
        parts = re.split(r"\b(?:because|causes?|allows?|uses?|means?|results? in)\b", text, flags=re.I)
        steps = [p.strip(" .;") for p in parts if len(p.strip().split()) >= 2][:5]
        steps_title = chain_title(text)
    if len(steps) >= 2:
        candidates.append(_candidate(
            "process", "native", "Process diagram", {"steps": steps, "title": steps_title}, fact,
            base["source"], base["source_title"],
            {"data_fit": 1, "explanatory": 0.9, "clarity": 0.8, "motion": 0.85,
             "readiness": 1, "cost": 1}))

    # The scene's own words as steps (Hinglish too), when they describe a chain of events.
    narration = scene.get("narration", "")
    asked_process = str(scene.get("visual") or "").lower() == "process"
    chain = extract_chain(narration, strong_only=not asked_process)
    if len(chain) >= 2:
        candidates.append(_candidate(
            "process", "native", "Process diagram", {"steps": chain, "title": chain_title(narration)},
            narration, "", "",
            {"data_fit": 0.8 if not asked_process else 0.75, "explanatory": 0.85, "clarity": 0.8,
             "motion": 0.85, "readiness": 1, "cost": 1}))

    # Versus card: two sides of a contrast the scene states ("lab mein ... lekin real life mein ...").
    versus = extract_versus(narration)
    if versus:
        asked_compare = str(scene.get("visual") or "").lower() == "comparison"
        candidates.append(_candidate(
            "versus", "native", "Versus card", versus, narration, "", "",
            {"data_fit": 0.75 if asked_compare else 0.65, "explanatory": 0.8, "clarity": 0.85, "motion": 0.8,
             "readiness": 1, "cost": 1}))

    vs = re.split(r"\s+(?:vs\.?|versus)\s+", topic.get("topic", ""), flags=re.I)
    if len(vs) == 2:
        candidates.append(_candidate(
            "dialogue", "native", "Two-character dialogue",
            {"left": vs[0][:24], "right": vs[1][:24],
             "left_line": scene.get("on_screen_text", "")[:60],
             "right_line": "The key difference"}, fact, base["source"], base["source_title"],
            {"data_fit": 0.6, "explanatory": 0.6, "clarity": 0.8, "motion": 0.75,
             "readiness": 1, "cost": 1}))

    asset = _asset_match(assets, text)
    if asset:
        candidates.append(_candidate(
            "local_asset", "local", asset.get("file", "Local asset"), asset, fact,
            base["source"], base["source_title"],
            {"data_fit": 0.8, "explanatory": 0.8, "clarity": 0.9, "motion": 0.55,
             "readiness": 1, "cost": 1}, asset=asset))

    if cfg.get("visuals", {}).get("use_manim") and manim_available():
        if any(marker in (topic.get("topic", "") + " " + text).lower() for marker in MATH_MARKERS):
            candidates.append(_candidate(
                "manim_scene", "manim", "Manim explainer", {"text": text[:180]}, fact,
                base["source"], base["source_title"],
                {"data_fit": 0.9, "explanatory": 1.0, "clarity": 0.9, "motion": 1.0,
                 "readiness": 0.8, "cost": 0.2}))

    used = used or {}
    media = media or {}
    centre = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", scene.get("on_screen_text") or topic.get("topic", "")).strip()

    # Headline: the scene's own words, huge, with the key word highlighted and an icon.
    if len(centre.split()) >= 2:
        candidates.append(_candidate(
            "headline", "native", "Kinetic headline", headline_data(centre),
            fact, base["source"], base["source_title"],
            {"data_fit": 0.6, "explanatory": 0.55, "clarity": 0.95, "motion": 0.8, "readiness": 1, "cost": 1}))

    # "AI vs Real CT" as a title is a contrast even when the narration does not spell out both sides.
    title_vs = re.match(r"^\s*(.{2,32}?)\s+(?:vs\.?|versus|v/s)\s+(.{2,32}?)\s*[?!.]*\s*$", centre, re.I)
    if title_vs and not versus:
        left, right = (title_vs.group(k).strip(" :-") for k in (1, 2))
        split = extract_versus(narration)
        candidates.append(_candidate(
            "versus", "native", "Versus card",
            {"left": {"title": left, "text": split["left"]["text"] if split else ""},
             "right": {"title": right, "text": split["right"]["text"] if split else ""}, "from_title": True},
            narration, "", "",
            {"data_fit": 0.6, "explanatory": 0.7, "clarity": 0.9, "motion": 0.8, "readiness": 1, "cost": 1}))

    # Map: a country the viewer hears or reads in this scene. Not from the research fact:
    # run 16 highlighted the USA ("United States Environmental Protection Agency" in the fact)
    # while the voice talked about Volkswagen.
    country = find_country(f"{scene.get('narration', '')} {scene.get('on_screen_text', '')}",
                           media.get("countries") or [])
    if country and not used.get("map"):
        candidates.append(_candidate(
            "map", "native", "World map", {"country": country, "label": country},
            fact, base["source"], base["source_title"],
            {"data_fit": 0.85, "explanatory": 0.7, "clarity": 0.85, "motion": 0.9, "readiness": 1, "cost": 1}))

    # A CC0 3D model of the thing the scene talks about ("TV", "laptop", "chip"), turning on a card.
    model = match_model(scene, media.get("models") or []) if not used.get("model3d") else None
    if model:
        hits, m = model
        candidates.append(_candidate(
            "model3d", "native", "3D model",
            {"url": Path(m["path"]).resolve().as_uri(), "model": m["id"], "label": centre, "chip": "IN 3D"},
            fact, m.get("source", ""), "",
            {"data_fit": min(0.85, 0.65 + 0.1 * len(hits)), "explanatory": 0.6, "clarity": 0.85, "motion": 0.95,
             "readiness": 0.9, "cost": 0.7}))

    # The trend's own page (e.g. the GitHub repo), scrolling in a browser window. Once per reel.
    page = media.get("source_page")
    if page and not used.get("source_page"):
        from_page = bool(fact_obj) and fact_obj.get("source") == page.get("url")
        candidates.append(_candidate(
            "source_page", "native", "Source page", dict(page), fact, page.get("url", ""),
            base["source_title"] or page.get("url", ""),
            {"data_fit": 1.0 if from_page else 0.8, "explanatory": 0.7, "clarity": 0.8, "motion": 0.9,
             "readiness": 1, "cost": 1}))

    # Concept diagram: the scene's own words, each with a matching icon where one exists.
    scene_words = list(dict.fromkeys(w for w in factcheck.terms(scene.get("narration", ""))
                                     if w not in factcheck.terms(centre, generic=False)))
    with_icons = [(w, icon_lib.match(w)) for w in scene_words]
    ranked = [p for p in with_icons if p[1]] + [p for p in with_icons if not p[1]]
    picked = ranked[:3]
    if len(picked) < 3:
        picked += [(w, icon_lib.match(w)) for w in factcheck.terms(topic.get("topic", ""), generic=False)
                   if w not in {p[0] for p in picked}][:3 - len(picked)]
    core_icon = next((m for m in icon_lib.for_text(centre, 1)), None)
    icon_count = sum(1 for _, m in picked if m)
    # Words of the subject, not of a figure of speech: run 20 drew "MEDICAL · LIFE · BOX" from
    # "life and death ka sawaal" and "'black box'". At least two words must be about the topic
    # (in its research fact, the topic title or the scene title), or the diagram loses points.
    subject = f"{fact_obj.get('text', '') if fact_obj else ''} {topic.get('topic', '')} {centre}".lower()
    grounded = sum(1 for w, _ in picked if factcheck.has_term(factcheck.stem(w), subject))
    vague = 0.15 if grounded < 2 else 0.0
    candidates.append(_candidate(
        "concept", "native", "Concept diagram",
        {"topic": centre, "keywords": [w for w, _ in picked],
         "icons": [m["svg"] if m else "" for _, m in picked],
         "icon_names": [m["name"] if m else "" for _, m in picked],
         "core_icon": core_icon["svg"] if core_icon else "", "grounded": grounded},
        fact, base["source"], base["source_title"],
        {"data_fit": 0.5, "explanatory": 0.45 + 0.05 * icon_count - vague,
         "clarity": 0.75 + 0.03 * icon_count - vague / 1.5,
         "motion": 0.5 + 0.03 * icon_count, "readiness": 1, "cost": 1}))

    for candidate in candidates:
        candidate["score"] = _score(candidate, previous_kind, used)
    return candidates


ONCE_PER_REEL = {"map", "source_page", "model3d"}  # striking once, repetitive twice


def repeats_title(candidate: dict, title: str, chosen: dict | None = None) -> bool:
    """A headline that only says the scene title again (plus the main card's number).

    Run 22: "5x zyada vulnerabilities" was the title above the 5x number card, then the same
    words came back as the beat-2 headline; run 23 did the same with "1962: 7.4°C RECORD".
    """
    if candidate.get("kind") != "headline":
        return False
    said = {factcheck.stem(w) for w in factcheck.terms(str((candidate.get("data") or {}).get("text", "")),
                                                        generic=False)}
    shown = f"{title} {json.dumps((chosen or {}).get('data') or {}, ensure_ascii=False, default=str)}"
    known = {factcheck.stem(w) for w in factcheck.terms(shown, generic=False)}
    return bool(said) and said <= known


def match_model(scene: dict, models: list[dict]) -> tuple[set, dict] | None:
    """(matching words, model) for the 3D model the scene's own words name, or None."""
    text = f"{scene.get('narration', '')} {scene.get('on_screen_text', '')}"
    words = {factcheck.stem(w) for w in factcheck.terms(text, generic=False)}
    # terms() skips 2-letter words, but "TV" and "PC" name things; longer generic words stay out
    # ("time" must not bring the clock model to every scene).
    words |= {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) == 2}
    best = None
    for m in models:
        hits = words & {factcheck.stem(w) for w in m.get("words", [])}
        if hits and hits <= WEAK_MODEL_WORDS:
            continue  # only a word with many meanings: run 25 showed a chess board for "cat-mouse game"
        if hits and (best is None or len(hits) > len(best[0])):
            best = (hits, m)
    return best


# Words that name a model's thing only sometimes ("game" in "cat and mouse game", "board" of a
# company, "time" in every sentence). Alone they never bring a 3D model.
WEAK_MODEL_WORDS = {factcheck.stem(w) for w in (
    "game", "board", "strategy", "time", "sound", "voice", "news", "loud", "price", "sale", "shop",
    "picture", "photo", "screen", "display", "watch", "hardware", "electronics")}


def _as_float(raw: str) -> float | None:
    try:
        return float(str(raw).replace(",", ""))
    except ValueError:
        return None


def said_in_scene(value, scene: dict) -> bool:
    """Is this number spoken or shown in the scene ("3,874" and "3874" count as the same)?"""
    want = _as_float(value)
    if want is None:
        return False
    text = f"{scene.get('narration', '')} {scene.get('on_screen_text', '')}"
    return any(abs((_as_float(n) or -1e18) - want) < 1e-9 for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text))


STRONG_FACT_MATCH = 0.35  # a fact this close to the scene may add numbers the voice does not say


# Hinglish verbs and fillers that the general stop list keeps, but that make no key phrase.
BEAT_SKIP = set("""diya diye di liya liye kiya kiye deta deti dete leta leti lete jaanta jaanti nikle nikla
lagta laga lagi lage mila mili mile bataya batayi kaha kehte hua hui hue rakhta rakhti chhod chhoda
chhodi chaukane taiyaar sawaal tak wahan yahan jagah tarah ek kardo band baat cheez cheezein log
logon dekha socho samjho sach sahi asli matlab yani khud apne ghanton shuru shuruat
isse iske usse unse kisi kisne lekar itni itna utna utni humne maine tumne unhone inhone bura acha accha
peeche aage jaisa jaise normally case kardi kardiya bhool gaye mein
check checks add added adding""".split())  # "CHECK ADD" with a tick icon in run 18's beat cards
MAX_BEAT_WORDS = 3


def _is_name(word: str) -> bool:
    """A word that can stand alone on a card: a name or code, not a common word ("AI", "reports")."""
    return len(word) >= 4 and (word[:1].isupper() or "-" in word or any(ch.isdigit() for ch in word))


def beat_phrase(beat_words: list[str], avoid: str = "", context: str = "") -> str | None:
    """2-3 key words spoken in one beat, in the order they were said, or None.

    Function words (English and Hinglish) split the beat into runs of content words; the
    run with the most specific words wins (icons, words from the research or topic, long
    words). A phrase made only of the scene title's words is skipped: it would repeat the card.
    """
    tokens = [re.sub(r"^[\"'“‘(]+|[\"'”’),.;:!?]+$", "", w) for w in beat_words]
    runs, run = [], []
    for tok in tokens:
        low = tok.lower()
        keep = (len(low) >= 3 and low not in factcheck.STOP and low not in BEAT_SKIP
                and re.match(r"^[A-Za-z][\w.+-]*$", tok)) or (tok.isupper() and 2 <= len(tok) <= 5)
        if keep:
            run.append(tok)
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    ctx_low = (context or "").lower()

    def weight(w: str) -> float:
        low = w.lower()
        return (2.0 * bool(icon_lib.match(low)) + 1.0 * factcheck.has_term(factcheck.stem(low), ctx_low)
                + 0.5 * (len(low) >= 5) + 0.5 * (w[:1].isupper() or w.isupper()))

    best, best_score = None, 0.0
    for run in runs:
        for i in range(len(run)):
            for j in range(i + 1, min(len(run), i + MAX_BEAT_WORDS) + 1):
                window = run[i:j]
                score = sum(weight(w) for w in window) + 0.3 * len(window)
                if len(window) == 1 and not _is_name(window[0]):
                    continue  # one word only when it is a name ("Toyota", "Qwen-Drive", "HMAC-SHA256")
                if score > best_score:
                    best, best_score = window, score
    if not best:
        return None
    avoid_words = {factcheck.stem(w) for w in factcheck.terms(avoid, generic=False)}
    if {factcheck.stem(w) for w in best} <= avoid_words:
        return None
    return " ".join(best)


def fill_beats(plan: list[dict | None], beats: list[list[tuple[float, float]]], words: list[str],
               times: list[tuple[float, float]], scenes: list[dict], context: str = "") -> int:
    """Give every beat of a scene its own picture.

    Run 18 held "MISSING INTEGRITY CHECK" on screen for three beats (about 9 s) because a
    scene only had one card. Beats beyond the scene's visuals get a beat card: a headline of
    the key words spoken in that beat. Returns how many were added. ``scenes`` are the plan
    scenes (title, kind) and ``context`` the research and topic words.
    """
    added = 0
    for entry in plan:
        if not entry or entry.get("kind") in ("asset", "manim_scene", "local_asset"):
            continue
        i = entry["scene_index"]
        if i >= len(beats) or i >= len(scenes):
            continue
        shown = 1 + len(entry.get("alternates") or [])
        title = scenes[i].get("title", "")
        for k, (a, b) in enumerate(beats[i]):
            if k < shown:
                continue
            spoken = [w for w, (s, _e) in zip(words, times) if a - 0.05 <= s < b - 0.05]
            phrase = beat_phrase(spoken, avoid=title, context=context)
            if not phrase:
                break  # reel.js shows card k on beat k: a gap would put later cards on the wrong beat
            data = headline_data(phrase)
            data["beat"] = k
            entry.setdefault("alternates", []).append({
                "kind": "headline", "renderer": "native", "label": "Beat card", "data": data,
                "fact": " ".join(spoken), "source": "", "source_title": "", "score": None, "beat_card": True})
            added += 1
    return added


def scene_errors(entry: dict, scene: dict, match: float = 0.0) -> list[str]:
    """Supervisor checks that need the scene itself.

    Numbers on screen must be ones the viewer hears or reads, unless the research fact is
    clearly about this scene (``match`` >= STRONG_FACT_MATCH), e.g. "Phone A lasts longer"
    with a chart of the sourced 12 h and 9 h. Run 16 showed '75' (from the 'FTP-75' test
    cycle in a Volkswagen fact, match 0.145) in a scene about TVs that never says 75.
    """
    kind, data = entry.get("kind"), entry.get("data") or {}
    spoken = spoken_numbers(scene)
    if kind == "number_card" and spoken and not said_in_scene(data.get("value", ""), scene):
        # the voice says another number: two numbers at once confuse (run 25: 300 TB said, 256 million shown)
        return [f"number {data.get('value')} is shown while the scene says {spoken[0]}"]
    if kind == "number_card" and spoken and not unit_said(str(data.get("unit") or ""), scene):
        return [f"{data.get('value')}{data.get('unit')} is shown, but the scene never says '{data.get('unit')}'"]
    if match >= STRONG_FACT_MATCH:
        return []
    if kind == "number_card" and not said_in_scene(data.get("value", ""), scene):
        return [f"number {data.get('value')} is not said or shown in this scene"]
    if kind in ("bar_chart", "line_chart", "table"):
        if not any(said_in_scene(p.get("value", ""), scene) for p in data.get("points", [])):
            return ["none of the chart values is said or shown in this scene"]
    return []


def local_path(src: str) -> Path | None:
    """File path for a ``file:///`` URI (spaces arrive as %20) or a plain path; None for web URLs."""
    if not src:
        return None
    if src.startswith("file:"):
        from urllib.parse import urlparse
        from urllib.request import url2pathname

        return Path(url2pathname(urlparse(src).path))
    if re.match(r"^[a-z][a-z0-9+.-]*://", src, re.I):
        return None
    return Path(src)

COUNTRY_ALIASES = {
    "USA": "United States of America", "U.S.": "United States of America", "America": "United States of America",
    "United States": "United States of America", "UK": "United Kingdom", "Britain": "United Kingdom",
    "England": "United Kingdom", "USSR": "Russia", "Soviet": "Russia", "Soviets": "Russia",
    "Korea": "South Korea", "Bharat": "India", "Holland": "Netherlands", "Czech Republic": "Czechia",
    "Congo": "Dem. Rep. Congo", "UAE": "United Arab Emirates",
}


def find_country(text: str, names: list[str]) -> str | None:
    """First country named in the text (exact capitalised name or a common alias)."""
    if not names or not text:
        return None
    known = set(names)
    for alias, real in COUNTRY_ALIASES.items():
        if real in known and re.search(rf"(?<![A-Za-z]){re.escape(alias)}(?![A-Za-z])", text):
            return real
    for name in sorted(names, key=len, reverse=True):
        if len(name) > 3 and re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text):
            return name
    return None


def _validate_entry(entry: dict) -> list[str]:
    errors = []
    kind = entry.get("kind")
    data = entry.get("data") or {}
    fact = entry.get("fact", "")
    if kind in ("bar_chart", "line_chart", "table"):
        points = data.get("points", [])
        if len(points) < 2:
            errors.append("chart/table needs at least two data points")
        units = {p.get("unit") for p in points}
        if len(units) > 1:
            errors.append("data points do not share a unit")
        for point in points:
            if str(point.get("value")) not in fact:
                errors.append(f"value {point.get('value')} is not present in the source fact")
            if not point.get("label"):
                errors.append("data point has no label")
    if kind == "number_card":
        value = str(data.get("value", ""))
        if not value or value not in fact:
            errors.append(f"number {value or '?'} is not present in the source fact")
        safe = {n["value"] for n in factcheck.numbers(fact)}
        if value and value not in safe:
            errors.append(f"number {value} looks like a year, version, footnote or unlabelled value")
        if not factcheck.terms(data.get("label", ""), generic=False):
            errors.append("number has no label explaining what it counts")
    if kind == "timeline" and len(data.get("events", [])) < 2:
        errors.append("timeline needs at least two events")
    if kind == "terminal" and not data.get("lines"):
        errors.append("terminal has no commands")
    if kind == "process":
        steps = data.get("steps", [])
        if len(steps) < 2:
            errors.append("process needs at least two steps")
        elif any(len(factcheck.terms(step, generic=False)) < 2 or len(step.split()) > MAX_STEP_WORDS
                 for step in steps):
            errors.append("process steps are sentence fragments, not steps")
    if kind == "local_asset":
        asset = entry.get("asset") or {}
        if not asset.get("license") or not asset.get("source"):
            errors.append("local asset is missing licence/source")
    if kind == "headline" and len(str(data.get("text", "")).split()) < 2:
        errors.append("headline needs at least two words")
    if kind == "map" and not data.get("country"):
        errors.append("map has no country")
    if kind == "model3d":
        path = local_path(str(data.get("url", "")))
        if path is None or not path.exists():
            errors.append("3D model file is missing")
    if kind == "versus":
        for side in ("left", "right"):
            part = data.get(side) or {}
            text_ok = data.get("from_title") or len(str(part.get("text", "")).split()) >= 2
            if not part.get("title") or not text_ok:
                errors.append(f"versus card has no {side} side")
    if kind == "source_page":
        src = str(data.get("src", ""))
        path = local_path(src)
        if not src or (path is not None and not path.exists()):
            errors.append("source page screenshot is missing")
    # Headline and map show the script's own words / place, not a research number, so they
    # need no citation. Every data visual (numbers, charts, tables, timelines) does.
    if not entry.get("source") and kind not in ("concept", "dialogue", "process", "asset", "local_asset",
                                                "headline", "map", "versus", "model3d"):
        errors.append("visual has no source citation")
    return errors


def assign_facts(scenes: list[dict], facts: list[dict]) -> list[tuple[dict | None, float]]:
    """Give each scene the research fact it is actually talking about.

    Every (scene, fact) pair is scored by shared content words and shared numbers.
    Pairs are then assigned strongest first, and each fact goes to one scene only, so
    a weak early scene cannot take the fact a later scene is clearly about, and the
    same number is never shown twice. Scenes left without a fact clearing
    ``MIN_FACT_MATCH`` get ``(None, best_score)``.
    """
    texts = [f"{s.get('narration', '')} {s.get('on_screen_text', '')} {s.get('visual_note', '')}"
             for s in scenes]
    pairs = sorted(((factcheck.match_score(text, fact.get("text", "")), si, fi)
                    for si, text in enumerate(texts) for fi, fact in enumerate(facts)),
                   reverse=True)
    best = [0.0] * len(scenes)
    for score, si, _ in pairs:
        best[si] = max(best[si], score)
    result: list[tuple[dict | None, float]] = [(None, round(b, 3)) for b in best]
    used_facts, done = set(), set()
    for score, si, fi in pairs:
        if score < MIN_FACT_MATCH:
            break
        if si in done or fi in used_facts:
            continue
        result[si] = (facts[fi], round(score, 3))
        done.add(si)
        used_facts.add(fi)
    return result


def plan_visuals(topic: dict, script: dict, cfg: dict, stock_flags: list[bool],
                 media: dict | None = None) -> list[dict | None]:
    """Choose one visual (plus an optional second one for beat 2) for every scene.

    ``media`` may carry ``countries`` (names on the bundled world map) and ``source_page``
    (a screenshot of the trend's page) so the planner can offer map and page scenes.
    """
    facts = [{**f, "text": factcheck.strip_citations(f.get("text", ""))}
             for f in (topic.get("research") or {}).get("facts", []) if f.get("text")]
    assets = load_assets(cfg)
    supervise = cfg.get("visuals", {}).get("supervisor_enabled", True)
    plan: list[dict | None] = [None] * (len(script["scenes"]) + 2)
    previous_kind = None
    used: dict[str, int] = {}
    assignments = assign_facts(script["scenes"], facts)
    for i, scene in enumerate(script["scenes"], start=1):
        fact_obj, match = assignments[i - 1]
        fact_text = fact_obj.get("text", "") if fact_obj else scene.get("narration", "")
        stock = stock_flags[i] if i < len(stock_flags) else False
        candidates = _candidates(topic, scene, fact_text, fact_obj, stock, assets, cfg, previous_kind,
                                 used, media)

        # The script writer's brief is a hint: it adds points, it never bypasses the data checks.
        brief = str(scene.get("visual") or "auto").lower()
        wanted = BRIEF_KINDS.get(brief, ())
        for candidate in candidates:
            if candidate["kind"] in wanted:
                candidate["score"] = round(candidate["score"] + BRIEF_BONUS, 1)
                candidate["breakdown"] = candidate.get("breakdown", []) + [
                    {"criterion": "writer brief", "value": 100, "weight": BRIEF_BONUS / 100,
                     "points": float(BRIEF_BONUS)}]

        valid = sorted((c for c in candidates if c["valid"]), key=lambda c: -c["score"])
        concept = next(c for c in candidates if c["kind"] == "concept")
        chosen, rejected_notes, approved = None, [], []
        supervisor_errors: dict[int, list[str]] = {}
        for candidate in valid:
            errors = (_validate_entry(candidate) + scene_errors(candidate, scene, match)) if supervise else []
            if errors:
                supervisor_errors[id(candidate)] = errors
                rejected_notes.append(f"{candidate['kind']}: {'; '.join(errors)}")
                continue
            approved.append(candidate)
        chosen = approved[0] if approved else concept
        if rejected_notes and chosen is not concept:
            chosen["reason"] = (f"{chosen['kind']} selected after supervisor rejected "
                                f"{'; '.join(rejected_notes)}")
        elif rejected_notes:
            chosen["reason"] = "Supervisor fallback: " + "; ".join(rejected_notes)
        else:
            chosen["reason"] = (
                f"{chosen['kind']} selected: score {chosen['score']}/100 "
                f"(data fit {chosen['scores']['data_fit']}, "
                f"explanation {chosen['scores']['explanatory']})"
            )
        chosen["fact_match"] = match
        chosen["fact_matched"] = fact_obj is not None
        chosen["brief"] = {
            "requested": brief, "note": scene.get("visual_note", ""),
            "honoured": brief == "auto" or chosen["kind"] in wanted,
        }
        if brief != "auto" and chosen["kind"] not in wanted:
            chosen["reason"] += f" · brief '{brief}' not possible with the available data"

        # A different, approved visual for the scene's second beat (pattern interrupt).
        # The concept diagram is never an alternate: it looks alike in every scene, so the
        # renderer's jump-zoom is the better beat change when no second data visual exists.
        alternate = next((c for c in approved if c is not chosen and c["kind"] != chosen["kind"]
                          and c["kind"] not in ("asset", "manim_scene", "concept")
                          and c["score"] >= MIN_ALTERNATE_SCORE
                          and not repeats_title(c, scene.get("on_screen_text", ""), chosen)), None)
        chosen["alternates"] = [{k: v for k, v in alternate.items() if k != "alternates"}] if alternate else []
        # Other visuals the supervisor approved: the director may swap one in (stages/director.py).
        chosen["approved"] = [{k: c[k] for k in ("kind", "renderer", "label", "data", "source", "source_title",
                                                  "fact", "score") if k in c}
                              for c in approved if c is not chosen and c["kind"] not in ("asset", "manim_scene")]
        # Every option the planner weighed, for the decision log.
        chosen["options"] = [
            decisions.option(
                c["kind"], c["score"], c.get("breakdown"),
                why=("supervisor: " + "; ".join(supervisor_errors[id(c)]) if id(c) in supervisor_errors
                     else "used for beat 2" if alternate is not None and c is alternate else ""),
                rejected=id(c) in supervisor_errors or not c["valid"])
            for c in sorted(candidates, key=lambda c: -c["score"])]
        chosen["scene_index"] = i
        plan[i] = chosen
        previous_kind = chosen["kind"]
        used[chosen["kind"]] = used.get(chosen["kind"], 0) + 1
        if alternate is not None and alternate["kind"] in ONCE_PER_REEL:
            used[alternate["kind"]] = used.get(alternate["kind"], 0) + 1  # shown as beat 2 counts too
    return plan


def _draw_robot(d, x, y, scale, accent):
    s = scale
    d.line((x + 50 * s, y, x + 50 * s, y - 18 * s), fill=accent + (255,), width=max(2, int(4 * s)))
    d.ellipse((x + 43 * s, y - 27 * s, x + 57 * s, y - 13 * s), fill=accent + (255,))
    d.rounded_rectangle((x, y, x + 96 * s, y + 74 * s), radius=int(18 * s),
                        fill=(22, 31, 51, 245), outline=accent + (240,), width=max(2, int(3 * s)))
    d.ellipse((x + 20 * s, y + 22 * s, x + 32 * s, y + 34 * s), fill=(255, 255, 255, 255))
    d.ellipse((x + 64 * s, y + 22 * s, x + 76 * s, y + 34 * s), fill=(255, 255, 255, 255))
    d.arc((x + 30 * s, y + 40 * s, x + 66 * s, y + 60 * s), 10, 170,
          fill=accent + (255,), width=max(2, int(3 * s)))
    d.rounded_rectangle((x + 18 * s, y + 80 * s, x + 78 * s, y + 128 * s), radius=int(12 * s),
                        fill=(22, 31, 51, 245), outline=accent + (220,), width=max(2, int(3 * s)))


def _render_number(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    d.text((box[0] + 30 * scale, box[1] + 30 * scale), "KEY NUMBER",
           font=_font(26 * scale), fill=tuple(accent) + (255,))
    unit = data.get("unit") or ""
    spacer = " " if unit[:1].isalpha() and len(unit) > 2 else ""
    value = f"{data.get('currency', '')}{data['value']}{spacer}{unit}"
    f = _font(110 * scale if len(value) <= 9 else 80 * scale)
    d.text(((box[0] + box[2]) // 2, box[1] + 120 * scale), value,
           font=f, fill=(255, 255, 255, 255), anchor="mm")
    lines = _wrap(data["label"], _font(34 * scale), box[2] - box[0] - 100 * scale, 3)
    _text(d, lines, (box[0] + box[2]) // 2, box[1] + 210 * scale,
          _font(34 * scale), (220, 226, 238, 255))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_chart(entry, W, H, colors, accent, scale, line=False):
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    points = data["points"][:5]
    title = data.get("title") or "Comparison"
    _text(d, _wrap(title, _font(40 * scale), box[2] - box[0] - 80 * scale, 2),
          (box[0] + box[2]) // 2, box[1] + 30 * scale, _font(40 * scale), (255, 255, 255, 255))
    values = [float(p["value"]) for p in points]
    max_value = max(values) or 1
    left, right = box[0] + 60 * scale, box[2] - 45 * scale
    top, bottom = box[1] + 130 * scale, box[3] - 90 * scale
    if line:
        coords = []
        for i, value in enumerate(values):
            x = left + (right - left) * i / max(1, len(values) - 1)
            y = bottom - (bottom - top) * value / max_value
            coords.append((x, y))
        d.line(coords, fill=tuple(accent) + (255,), width=max(3, int(6 * scale)))
        for (x, y), point in zip(coords, points):
            r = 8 * scale
            d.ellipse((x - r, y - r, x + r, y + r), fill=tuple(accent) + (255,))
            _text(d, [point["label"][:18]], x, y + 18 * scale, _font(22 * scale), (230, 235, 248, 255))
    else:
        row_h = (bottom - top) / max(1, len(points))
        for i, (point, value) in enumerate(zip(points, values)):
            y = top + i * row_h
            label = f"{point['label']} · {point['value']}{point['unit']}"
            _text(d, _wrap(label, _font(26 * scale), right - left, 1), left, y,
                  _font(26 * scale), (235, 238, 248, 255))
            bar_y = y + 38 * scale
            bar_w = (right - left) * value / max_value
            d.rounded_rectangle((left, bar_y, left + bar_w, bar_y + 24 * scale),
                                radius=int(10 * scale), fill=tuple(colors[i % len(colors)]) + (240,))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_table(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    points = entry["data"]["points"][:5]
    title = entry["data"].get("title") or "Comparison"
    _text(d, _wrap(title, _font(40 * scale), box[2] - box[0] - 80 * scale, 2),
          (box[0] + box[2]) // 2, box[1] + 30 * scale, _font(40 * scale), (255, 255, 255, 255))
    top = box[1] + 130 * scale
    row_h = (box[3] - top - 70 * scale) / max(1, len(points))
    max_value = max(float(p["value"]) for p in points)
    for i, point in enumerate(points):
        y = top + i * row_h
        fill = (25, 35, 58, 230) if i % 2 == 0 else (16, 24, 42, 230)
        d.rounded_rectangle((box[0] + 25 * scale, y, box[2] - 25 * scale, y + row_h - 8 * scale),
                            radius=int(12 * scale), fill=fill)
        color = tuple(accent) + (255,) if float(point["value"]) == max_value else (235, 238, 248, 255)
        label = f"{point['label']}: {point['value']}{point['unit']}"
        _text(d, _wrap(label, _font(28 * scale), box[2] - box[0] - 90 * scale, 2),
              box[0] + 45 * scale, y + 12 * scale, _font(28 * scale), color)
    _source_footer(d, box, entry, scale)
    return overlay


def _render_timeline(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    events = entry["data"]["events"][:5]
    _text(d, ["TIMELINE"], (box[0] + box[2]) // 2, box[1] + 30 * scale,
          _font(40 * scale), (255, 255, 255, 255))
    x = box[0] + 90 * scale
    d.line((x, box[1] + 120 * scale, x, box[3] - 80 * scale), fill=tuple(accent) + (220,),
           width=max(3, int(5 * scale)))
    step = (box[3] - box[1] - 210 * scale) / max(1, len(events))
    for i, event in enumerate(events):
        y = box[1] + 135 * scale + i * step
        d.ellipse((x - 10 * scale, y, x + 10 * scale, y + 20 * scale), fill=tuple(accent) + (255,))
        _text(d, [event["year"]], x + 35 * scale, y - 5 * scale,
              _font(30 * scale), tuple(accent) + (255,))
        _text(d, _wrap(event["event"], _font(25 * scale), box[2] - x - 90 * scale, 2),
              x + 35 * scale, y + 32 * scale, _font(25 * scale), (230, 235, 248, 255))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_process(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    steps = entry["data"]["steps"][:4]
    _text(d, [entry["data"].get("title") or "HOW IT WORKS"], (box[0] + box[2]) // 2, box[1] + 30 * scale,
          _font(38 * scale), (255, 255, 255, 255))
    top = box[1] + 115 * scale
    row_h = (box[3] - top - 70 * scale) / max(1, len(steps))
    for i, step in enumerate(steps):
        y = top + i * row_h
        d.rounded_rectangle((box[0] + 45 * scale, y, box[2] - 45 * scale, y + row_h - 16 * scale),
                            radius=int(16 * scale), fill=(22, 31, 51, 245),
                            outline=tuple(colors[i % len(colors)]) + (220,), width=max(2, int(3 * scale)))
        d.ellipse((box[0] + 60 * scale, y + 12 * scale, box[0] + 100 * scale, y + 52 * scale),
                  fill=tuple(accent) + (255,))
        _text(d, [str(i + 1)], box[0] + 80 * scale, y + 17 * scale,
              _font(24 * scale), (15, 15, 15, 255))
        _text(d, _wrap(step, _font(27 * scale), box[2] - box[0] - 190 * scale, 2),
              box[0] + 120 * scale, y + 14 * scale, _font(27 * scale), (235, 238, 248, 255))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_terminal(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    d.rounded_rectangle((box[0] + 30 * scale, box[1] + 40 * scale,
                         box[2] - 30 * scale, box[3] - 60 * scale),
                        radius=int(18 * scale), fill=(5, 9, 16, 250),
                        outline=(80, 100, 130, 220), width=2)
    for i, color in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
        x = box[0] + 55 * scale + i * 32 * scale
        d.ellipse((x, box[1] + 60 * scale, x + 16 * scale, box[1] + 76 * scale), fill=color + (255,))
    y = box[1] + 110 * scale
    for line in entry["data"]["lines"][:5]:
        _text(d, _wrap("$ " + line, _font(25 * scale), box[2] - box[0] - 120 * scale, 2),
              box[0] + 55 * scale, y, _font(25 * scale), (110, 240, 160, 255))
        y += 70 * scale
    _source_footer(d, box, entry, scale)
    return overlay


def _render_dialogue(entry, W, H, colors, accent, scale, robot=True):
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    mid = (box[0] + box[2]) // 2
    d.line((mid, box[1] + 90 * scale, mid, box[3] - 60 * scale), fill=(80, 100, 140, 200),
           width=max(2, int(3 * scale)))
    for x, name, line, color in (
        (box[0] + 60 * scale, data["left"], data["left_line"], colors[0]),
        (mid + 40 * scale, data["right"], data["right_line"], colors[1 % len(colors)]),
    ):
        if robot:
            _draw_robot(d, x + 50 * scale, box[1] + 110 * scale, 0.7 * scale, tuple(color))
        _text(d, [name.upper()], x + 100 * scale, box[1] + 95 * scale,
              _font(30 * scale), tuple(color) + (255,))
        _text(d, _wrap(line or "The key difference", _font(25 * scale),
                       mid - box[0] - 120 * scale, 3), x, box[1] + 250 * scale,
              _font(25 * scale), (235, 238, 248, 255))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_concept(entry, W, H, colors, accent, scale, robot=True):
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    d.rounded_rectangle((cx - 180 * scale, cy - 70 * scale, cx + 180 * scale, cy + 70 * scale),
                        radius=int(24 * scale), fill=(35, 46, 75, 250),
                        outline=tuple(accent) + (230,), width=max(2, int(3 * scale)))
    _text(d, _wrap(data.get("topic", "Idea"), _font(36 * scale), 320 * scale, 2),
          cx, cy - 28 * scale, _font(36 * scale), (255, 255, 255, 255))
    keywords = (data.get("keywords") or ["IDEA", "FACT", "RESULT"])[:3]
    positions = [
        (box[0] + 45 * scale, box[1] + 100 * scale),
        (box[2] - 260 * scale, box[1] + 100 * scale),
        (cx - 110 * scale, box[3] - 140 * scale),
    ]
    for (x, y), word in zip(positions, keywords):
        d.rounded_rectangle((x, y, x + 220 * scale, y + 90 * scale), radius=int(18 * scale),
                            fill=(20, 29, 48, 245), outline=tuple(accent) + (180,), width=2)
        _text(d, _wrap(word.upper(), _font(25 * scale), 190 * scale, 2),
              x + 110 * scale, y + 20 * scale, _font(25 * scale), (235, 238, 248, 255))
    if robot:
        _draw_robot(d, box[2] - 130 * scale, box[3] + 12 * scale, 0.7 * scale, tuple(accent))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_local_asset(entry, W, H, colors, accent, scale):
    overlay, d, box = _panel(W, H, colors, accent)
    asset = entry["asset"]
    try:
        img = Image.open(asset["path"]).convert("RGB")
        target_w = int(box[2] - box[0] - 80 * scale)
        target_h = int(box[3] - box[1] - 130 * scale)
        img.thumbnail((target_w, target_h), Image.LANCZOS)
        x = int((box[0] + box[2] - img.width) // 2)
        y = int(box[1] + 80 * scale)
        overlay.alpha_composite(img.convert("RGBA"), (x, y))
        d.rounded_rectangle((x, y, x + img.width, y + img.height), radius=int(12 * scale),
                            outline=tuple(accent) + (200,), width=max(2, int(3 * scale)))
    except Exception:
        return _render_concept(entry, W, H, colors, accent, scale)
    _source_footer(d, box, entry, scale)
    return overlay


def headline_data(text: str) -> dict:
    """Headline card data: the key word to highlight and a matching icon.

    A negative title ("MISSING INTEGRITY CHECK", "Not ready yet") highlights the negating word
    and gets the negative icon (circle-x, shield-x...), never a tick.
    """
    words = factcheck.terms(text, generic=False)
    neg = icon_lib.negated(text)
    keyword, icon = "", None
    for w in words:
        found = icon_lib.match(w)
        if found:
            keyword, icon = w, found
            break
    if not keyword and words:
        keyword = max(words, key=len)
    if neg:
        icon = icon_lib.negative(keyword or neg) or icon
        keyword = neg
    return {"text": text, "keyword": keyword, "icon": icon["svg"] if icon else "",
            "icon_name": icon["name"] if icon else ""}


def keep_case(word: str) -> bool:
    """Words whose small letters matter: "TVs", "GPUs", "LLMs", "iPhone", "macOS"."""
    core = re.sub(r"[^A-Za-z0-9]", "", word)
    return bool(re.fullmatch(r"[A-Z0-9]{2,}s", core) or re.match(r"[a-z]+[A-Z]", core))


def smart_upper(text: str) -> str:
    """Uppercase for titles, without turning "TVs" into "TVS" (a different name)."""
    return " ".join(w if keep_case(w) else w.upper() for w in str(text).split(" "))


def _render_headline(entry, W, H, colors, accent, scale):
    """Pillow fallback for the kinetic headline: big words, the key word in the accent colour."""
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    text = str(data.get("text") or entry.get("label") or "")
    keyword = str(data.get("keyword") or "").lower()
    font = _font(84 * scale if len(text) <= 28 else 64 * scale)
    lines = _wrap(smart_upper(text), font, box[2] - box[0] - 90 * scale, 4)
    line_h = font.size * 1.18
    y = (box[1] + box[3]) / 2 - line_h * len(lines) / 2
    for line in lines:
        words = line.split()
        widths = [d.textlength(w + " ", font=font) for w in words]
        x = (box[0] + box[2]) / 2 - sum(widths) / 2
        for word, width in zip(words, widths):
            hit = keyword and re.sub(r"\W", "", word.lower()).startswith(keyword[:5])
            d.text((x, y), word, font=font, fill=(tuple(accent) if hit else (255, 255, 255)) + (255,))
            x += width
        y += line_h
    _source_footer(d, box, entry, scale)
    return overlay


def _render_versus(entry, W, H, colors, accent, scale):
    """Pillow fallback for the versus card: two stacked sides with a VS badge between them."""
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry["data"]
    mid = (box[1] + box[3]) / 2
    pad = 30 * scale
    for (side, top, bottom, color) in (("left", box[1] + pad, mid - 40 * scale, tuple(colors[0])),
                                       ("right", mid + 40 * scale, box[3] - 60 * scale, tuple(accent))):
        part = data.get(side) or {}
        d.rounded_rectangle((box[0] + pad, top, box[2] - pad, bottom), radius=int(22 * scale),
                            fill=(22, 31, 51, 245), outline=color + (230,), width=max(2, int(3 * scale)))
        _text(d, [smart_upper(part.get("title", ""))[:28]], (box[0] + box[2]) // 2, top + 18 * scale,
              _font(36 * scale), color + (255,))
        _text(d, _wrap(part.get("text", ""), _font(28 * scale), box[2] - box[0] - 4 * pad, 3),
              (box[0] + box[2]) // 2, top + 72 * scale, _font(28 * scale), (235, 238, 248, 255))
    r = 46 * scale
    cx = (box[0] + box[2]) / 2
    d.ellipse((cx - r, mid - r, cx + r, mid + r), fill=tuple(accent) + (255,))
    d.text((cx, mid), "VS", font=_font(40 * scale), fill=(15, 15, 15, 255), anchor="mm")
    _source_footer(d, box, entry, scale)
    return overlay


def _render_map(entry, W, H, colors, accent, scale):
    """Pillow fallback for the map scene: a simple globe with a pin and the country name."""
    overlay, d, box = _panel(W, H, colors, accent)
    cx, cy = (box[0] + box[2]) // 2, box[1] + (box[3] - box[1]) * 0.42
    r = min(box[2] - box[0], box[3] - box[1]) * 0.30
    line = (90, 120, 160, 200)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=line, width=max(2, int(3 * scale)))
    for k in (0.35, 0.7):
        d.ellipse((cx - r * k, cy - r, cx + r * k, cy + r), outline=line, width=max(1, int(2 * scale)))
        d.line((cx - r * (1 - k * k / 2), cy - r * k, cx + r * (1 - k * k / 2), cy - r * k), fill=line, width=2)
        d.line((cx - r * (1 - k * k / 2), cy + r * k, cx + r * (1 - k * k / 2), cy + r * k), fill=line, width=2)
    d.line((cx - r, cy, cx + r, cy), fill=line, width=2)
    pin = 34 * scale
    d.ellipse((cx - pin, cy - 2.2 * pin, cx + pin, cy - 0.2 * pin), fill=tuple(accent) + (255,))
    d.polygon([(cx - pin * 0.7, cy - 0.8 * pin), (cx + pin * 0.7, cy - 0.8 * pin), (cx, cy + 0.4 * pin)],
              fill=tuple(accent) + (255,))
    d.ellipse((cx - pin * 0.38, cy - 1.58 * pin, cx + pin * 0.38, cy - 0.82 * pin), fill=(20, 29, 48, 255))
    label = str((entry.get("data") or {}).get("label") or (entry.get("data") or {}).get("country") or "")
    _text(d, _wrap(label.upper(), _font(56 * scale), box[2] - box[0] - 80 * scale, 2),
          cx, cy + r + 40 * scale, _font(56 * scale), (255, 255, 255, 255))
    _source_footer(d, box, entry, scale)
    return overlay


def _render_source_page(entry, W, H, colors, accent, scale):
    """Pillow fallback for the source page: the screenshot inside a browser window frame."""
    overlay, d, box = _panel(W, H, colors, accent)
    data = entry.get("data") or {}
    path = local_path(str(data.get("src", "")))
    if path is None or not path.exists():
        raise ValueError("source page screenshot is missing")
    bar = 56 * scale
    x0, y0, x1 = box[0] + 30 * scale, box[1] + 40 * scale, box[2] - 30 * scale
    y1 = box[3] - 70 * scale
    d.rounded_rectangle((x0, y0, x1, y1), radius=int(16 * scale), fill=(245, 246, 248, 255))
    d.rounded_rectangle((x0, y0, x1, y0 + bar), radius=int(16 * scale), fill=(222, 225, 232, 255))
    for i, color in enumerate(((255, 95, 86), (255, 189, 46), (39, 201, 63))):
        x = x0 + 24 * scale + i * 30 * scale
        d.ellipse((x, y0 + bar / 2 - 8 * scale, x + 16 * scale, y0 + bar / 2 + 8 * scale), fill=color + (255,))
    url = re.sub(r"^https?://", "", str(data.get("url", "")))[:48]
    d.text((x0 + 130 * scale, y0 + bar / 2), url, font=_font(22 * scale), fill=(60, 64, 72, 255), anchor="lm")
    img = Image.open(path).convert("RGB")
    target_w = int(x1 - x0)
    img = img.resize((target_w, max(1, int(img.height * target_w / img.width))), Image.LANCZOS)
    img = img.crop((0, 0, target_w, min(img.height, int(y1 - y0 - bar))))
    overlay.alpha_composite(img.convert("RGBA"), (int(x0), int(y0 + bar)))
    _source_footer(d, box, entry, scale)
    return overlay


def render_manim_scene(entry: dict, workdir: Path, W: int, H: int, fps: int) -> Path | None:
    if not manim_available():
        return None
    folder = workdir / "manim"
    folder.mkdir(parents=True, exist_ok=True)
    scene_file = folder / f"scene_{entry['scene_index']}.py"
    title = entry.get("label", "Explainer")
    body = entry.get("fact", "")[:180]
    scene_file.write_text(f'''from manim import *
config.pixel_width = {W}
config.pixel_height = {H}
config.frame_width = 9
config.frame_height = 16

class ReelScene(Scene):
    def construct(self):
        self.camera.background_color = "#0b0d12"
        title = Text({title!r}, font_size=44).to_edge(UP)
        body = Text({body!r}, font_size=26).scale_to_fit_width(config.frame_width - 1)
        body.next_to(title, DOWN)
        dot = Dot(color=YELLOW).next_to(body, DOWN)
        self.play(Write(title), run_time=0.7)
        self.play(FadeIn(body), run_time=0.7)
        self.play(GrowFromCenter(dot), run_time=0.5)
        self.wait({max(0.1, 0.1)})
''', encoding="utf-8")
    try:
        subprocess.run(
            ["manim", "-ql", "--fps", str(fps), "--media_dir", str(folder / "media"),
             "--output_file", f"scene_{entry['scene_index']}", str(scene_file), "ReelScene"],
            cwd=folder, capture_output=True, text=True, timeout=180, check=True)
        videos = sorted((folder / "media").rglob("*.mp4"), key=lambda p: p.stat().st_mtime)
        return videos[-1] if videos else None
    except Exception:
        return None


def _render_kind(entry, W, H, colors, accent, scale, robot=True) -> Image.Image:
    kind = entry["kind"]
    if kind == "number_card":
        image = _render_number(entry, W, H, colors, accent, scale)
    elif kind == "bar_chart":
        image = _render_chart(entry, W, H, colors, accent, scale, line=False)
    elif kind == "line_chart":
        image = _render_chart(entry, W, H, colors, accent, scale, line=True)
    elif kind == "table":
        image = _render_table(entry, W, H, colors, accent, scale)
    elif kind == "timeline":
        image = _render_timeline(entry, W, H, colors, accent, scale)
    elif kind == "process":
        image = _render_process(entry, W, H, colors, accent, scale)
    elif kind == "terminal":
        image = _render_terminal(entry, W, H, colors, accent, scale)
    elif kind == "dialogue":
        image = _render_dialogue(entry, W, H, colors, accent, scale, robot)
    elif kind == "local_asset":
        image = _render_local_asset(entry, W, H, colors, accent, scale)
    elif kind == "headline":
        image = _render_headline(entry, W, H, colors, accent, scale)
    elif kind == "map":
        image = _render_map(entry, W, H, colors, accent, scale)
    elif kind == "source_page":
        image = _render_source_page(entry, W, H, colors, accent, scale)
    elif kind == "versus":
        image = _render_versus(entry, W, H, colors, accent, scale)
    elif kind == "model3d":  # Pillow cannot draw 3D: show the scene's words as a headline instead
        data = entry.get("data") or {}
        image = _render_headline({**entry, "data": {"text": data.get("label") or entry.get("label", ""),
                                                    "keyword": ""}}, W, H, colors, accent, scale)
    else:
        image = _render_concept(entry, W, H, colors, accent, scale, robot)
    stat = ImageStat.Stat(image)
    if image.getbbox() is None or sum(stat.var) / len(stat.var) < 0.5:
        raise ValueError("rendered visual is blank")
    return image


def render_visuals(plan: list[dict | None], W: int, H: int, colors: list, accent,
                   workdir: Path, log, robot: bool = True) -> list[dict | None]:
    """Render approved plan entries to overlay images (or Manim video paths)."""
    rendered: list[dict | None] = [None] * len(plan)
    if W < 480 or H < 640:
        return rendered
    scale = W / 1080
    for i, entry in enumerate(plan):
        if not entry:
            continue
        kind = entry["kind"]
        if kind == "asset":
            continue
        try:
            if kind == "manim_scene":
                video_path = render_manim_scene(entry, workdir, W, H, 30)
                if video_path:
                    rendered[i] = {"kind": "manim_video", "label": entry["label"],
                                   "video_path": str(video_path)}
                    log(f"Visual scene {i}: Manim explainer rendered")
                    continue
                log(f"Visual scene {i}: Manim unavailable/failed; using native fallback", "warn")
                entry = {**entry, "kind": "concept", "data": {"topic": entry.get("label", ""), "keywords": []}}
                kind = "concept"
            image = _render_kind(entry, W, H, colors, accent, scale, robot)
            alts = []
            for alternate in entry.get("alternates", []):
                try:
                    alts.append(_render_kind(alternate, W, H, colors, accent, scale, robot))
                except Exception as e:
                    log(f"Visual scene {i}: alternate {alternate['kind']} skipped ({type(e).__name__})", "warn")
            rendered[i] = {"kind": kind, "label": entry["label"], "image": image, "alts": alts}
            extra = f" + {entry['alternates'][0]['label']} for beat 2" if alts else ""
            log(f"Visual scene {i}: {entry['label']} ({entry.get('score', 0)}/100){extra}")
        except Exception as e:
            log(f"Visual scene {i}: {kind} failed ({type(e).__name__}); using concept", "warn")
            fallback = {**entry, "kind": "concept", "data": {"topic": entry.get("label", ""), "keywords": []}}
            rendered[i] = {"kind": "concept", "label": "Concept diagram",
                           "image": _render_concept(fallback, W, H, colors, accent, scale, robot)}
    return rendered
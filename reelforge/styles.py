"""Style packs and the motion library for the HTML render engine.

A style pack is a complete look: fonts, colours, background, card and caption style, and
which motion presets it prefers. ``choose_pack`` gives every pack points (topic fit,
language, variety against recent reels, how much data the reel shows) and records the
decision. ``plan_motion`` then picks a title entrance, scene transition and emphasis move
for every scene from the pack's preferences, avoiding repeats, deterministically.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import decisions, factcheck

DEVANAGARI = "'Noto Sans Devanagari', 'Baloo 2'"  # fallback for fonts without Hindi letters

PACKS = {
    "neon-data": {
        "label": "Neon Data", "mood": "dark tech look with glowing data cards",
        "fonts": {"head": f"'Space Grotesk', {DEVANAGARI}", "body": f"'Inter', {DEVANAGARI}",
                  "num": "'Space Grotesk', 'Inter'"},
        "head_weight": 700, "uppercase": True, "palette": "theme", "bg": "blobs",
        "colors": {"bg": "#05070d", "ink": "#ffffff", "muted": "#c9d3e6", "accent": "#ffd60a"},
        "enter": ["pop", "rise", "split-chars", "scramble"], "transition": ["crossfade", "gl:GlitchMemories", "zoom", "gl:CrossZoom", "slide-up"],
        "emphasis": ["glow", "pulse", "underline"],
        "fx": {"grain": 0.03, "leaks": "cool", "vignette": 0.35},
        "topics": "data ai model chip gpu speed benchmark battery percent number research science space "
                  "satellite quantum energy fastest compute token parameter",
        "likes": {"number_card": 1, "bar_chart": 1, "line_chart": 1, "table": 1},
    },
    "editorial-light": {
        "label": "Editorial Light", "mood": "clean light pages, serif headlines, news style",
        "fonts": {"head": f"'Instrument Serif', 'DM Serif Display', {DEVANAGARI}",
                  "body": f"'Inter', {DEVANAGARI}", "num": "'DM Serif Display', 'Inter'"},
        "head_weight": 400, "uppercase": False, "palette": "fixed", "bg": "editorial",
        "colors": {"bg": "#f3efe6", "ink": "#121212", "muted": "#4b4b4b", "accent": "#e63946",
                   "c1": "#e63946", "c2": "#1d3557", "c3": "#457b9d"},
        "enter": ["mask-reveal", "rise", "wipe-up", "typewriter"], "transition": ["wipe", "gl:FilmBurn", "crossfade", "slide-up", "gl:DirectionalWarp"],
        "emphasis": ["underline", "highlight", "pulse"],
        "fx": {"grain": 0.04, "leaks": "warm", "vignette": 0.12},
        "topics": "news why history business company law policy economy explained story launch "
                  "announced report market deal court privacy",
        "likes": {"timeline": 1, "table": 1, "source_page": 1},
    },
    "paper-tutorial": {
        "label": "Paper Tutorial", "mood": "notebook paper, hand-drawn boxes and marker",
        "fonts": {"head": "'Permanent Marker', 'Kalam'", "body": "'Kalam', 'Patrick Hand'",
                  "num": "'Permanent Marker', 'Kalam'"},
        "head_weight": 400, "uppercase": False, "palette": "fixed", "bg": "paper",
        "colors": {"bg": "#fbf7ee", "ink": "#1f2a44", "muted": "#3c4a66", "accent": "#ff6b35",
                   "c1": "#2a6fdb", "c2": "#ff6b35", "c3": "#2bb673"},
        "enter": ["draw", "typewriter", "pop", "rise"], "transition": ["slide-up", "gl:InvertedPageCurl", "crossfade", "gl:BrushWipe", "wipe"],
        "emphasis": ["highlight", "wiggle", "underline"],
        "fx": {"grain": 0.04, "leaks": "", "vignette": 0.08},
        "topics": "how tutorial step steps guide learn install command trick tip setup use build make "
                  "code python terminal works explain beginner",
        "likes": {"process": 1, "terminal": 1, "concept": 1},
        "sketch": True,
    },
    "bold-kinetic": {
        "label": "Bold Kinetic", "mood": "huge uppercase type, black and yellow, fast cuts",
        "fonts": {"head": f"'Anton', 'Bebas Neue', {DEVANAGARI}", "body": f"'Poppins', {DEVANAGARI}",
                  "num": "'Anton', 'Bebas Neue'"},
        "head_weight": 400, "uppercase": True, "palette": "fixed", "bg": "kinetic",
        "colors": {"bg": "#0a0a0a", "ink": "#ffffff", "muted": "#d6d6d6", "accent": "#ffe600",
                   "c1": "#ffe600", "c2": "#ff3d00", "c3": "#ffffff"},
        "enter": ["slam", "split-chars", "flip", "pop"], "transition": ["whip", "gl:GlitchDisplace", "flash", "gl:SpeedLines", "zoom"],
        "emphasis": ["wiggle", "pulse", "glow"],
        "fx": {"grain": 0.05, "leaks": "hot", "vignette": 0.3},
        "topics": "myth secret shocking never crazy insane versus vs biggest fastest truth lie wrong "
                  "danger warning banned hidden mistake",
        "likes": {"headline": 1, "dialogue": 1, "number_card": 1},
    },
    "desi-pop": {
        "label": "Desi Pop", "mood": "warm saffron-magenta colours, rounded Hindi-friendly type",
        "fonts": {"head": "'Baloo 2', 'Mukta'", "body": "'Mukta', 'Baloo 2'", "num": "'Baloo 2', 'Mukta'"},
        "head_weight": 800, "uppercase": False, "palette": "fixed", "bg": "warm",
        "colors": {"bg": "#2a0f3a", "ink": "#ffffff", "muted": "#f5dcff", "accent": "#ffb703",
                   "c1": "#ff5d8f", "c2": "#ffb703", "c3": "#8338ec"},
        "enter": ["pop", "rise", "split-chars", "flip"], "transition": ["zoom", "gl:ColorPowder", "crossfade", "gl:Ripple", "slide-up"],
        "emphasis": ["pulse", "glow", "wiggle"],
        "fx": {"grain": 0.03, "leaks": "festive", "vignette": 0.3},
        "topics": "india indian desi hindi bharat rupee upi jio isro cricket festival",
        "likes": {"headline": 1, "number_card": 1},
        "language_bonus": ("hindi", "hinglish"),
    },
}

# Motion presets understood by reel.js (names only; the animations live in JavaScript).
MOTION = {
    "enter": {"pop": "scale up with a bounce", "rise": "slide up and fade in", "slam": "drop in from large",
              "split-chars": "letters fly in one by one", "scramble": "letters decode into the word",
              "mask-reveal": "wipe the text into view", "wipe-up": "reveal from the bottom edge",
              "typewriter": "type the title out", "draw": "pen-stroke underline, then the words", "flip": "flip down in 3D"},
    "transition": {"crossfade": "dissolve", "zoom": "zoom through", "slide-up": "next scene slides up",
                   "wipe": "diagonal wipe", "whip": "fast horizontal whip", "flash": "white flash cut",
                   # GPU transitions (gl-transitions, drawn with WebGL from both scenes' pictures)
                   "gl:GlitchMemories": "digital glitch with colour split", "gl:CrossZoom": "zoom-blur crossfade",
                   "gl:FilmBurn": "film-burn light leak", "gl:DirectionalWarp": "smeared diagonal wipe",
                   "gl:InvertedPageCurl": "page curls over", "gl:BrushWipe": "paint-brush strokes",
                   "gl:GlitchDisplace": "blocky glitch", "gl:SpeedLines": "comic speed lines",
                   "gl:ColorPowder": "colour powder burst", "gl:Ripple": "water ripple",
                   "gl:WarpSpeed": "jump to light speed", "gl:Swirl": "swirl", "gl:Dreamy": "dreamy wave",
                   "gl:Pixelize": "pixelate"},
    "emphasis": {"glow": "keyword glows", "pulse": "card pulses", "underline": "line draws under the title",
                 "highlight": "marker sweep behind the keyword", "wiggle": "quick wiggle"},
}


def pack(pack_id: str) -> dict:
    return PACKS.get(pack_id) or PACKS["neon-data"]


def _recent_packs(limit: int = 5) -> list[str]:
    try:
        from . import db

        rows = db.q("SELECT output FROM stages WHERE stage='video' AND output IS NOT NULL "
                    "ORDER BY run_id DESC LIMIT ?", (limit,))
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            p = (json.loads(r["output"]).get("plan") or {}).get("style_pack")
        except (ValueError, AttributeError):
            p = None
        if p:
            out.append(p)
    return out


def choose_pack(ctx, cfg: dict, topic: dict, script: dict, visual_kinds: list[str],
                recent: list[str] | None = None) -> str:
    """Pick the style pack with the most points (or the one fixed in Settings)."""
    dcfg = cfg.get("design", {}) or {}
    wanted = str(dcfg.get("style_pack", "auto"))
    allowed = [p for p in (dcfg.get("packs") or list(PACKS)) if p in PACKS] or list(PACKS)
    recent = _recent_packs() if recent is None else recent
    language = str(cfg.get("channel", {}).get("language", "")).lower()
    text = " ".join([topic.get("topic", ""), topic.get("angle", ""), script.get("hook", "")]
                    + [s.get("on_screen_text", "") for s in script.get("scenes", [])])
    words = {factcheck.stem(w) for w in factcheck.terms(text, generic=False)}
    options = []
    for pid in PACKS:
        p = PACKS[pid]
        vocab = {factcheck.stem(w) for w in p["topics"].split()}
        hits = len(words & vocab)
        topic_fit = min(100, 30 + 25 * hits)
        lang = 100 if language in p.get("language_bonus", ()) else 60  # a pack made for this language
        likes = p.get("likes", {})
        data_fit = 100 * sum(1 for k in visual_kinds if k in likes) / max(1, len(visual_kinds))
        last = recent[:3]
        variety = 100 - (60 if last[:1] == [pid] else 0) - 20 * last[1:].count(pid)
        pts, br = decisions.parts(topic_fit=(topic_fit, 0.40), language=(lang, 0.15),
                                  variety=(max(0, variety), 0.30), visual_fit=(data_fit, 0.15))
        why = f"{hits} topic word(s) match · {p['mood']}"
        if pid not in allowed:
            options.append(decisions.option(pid, pts, br, why="turned off in Settings", rejected=True))
        else:
            options.append(decisions.option(pid, pts, br, why=why))
    if wanted in PACKS:
        chosen, rule = wanted, f"fixed in Settings (design.style_pack = {wanted})"
    else:
        chosen = max((o for o in options if not o["rejected"]), key=lambda o: o["points"])["name"]
        rule = "most points (topic fit 40% + variety vs last 3 reels 30% + language 15% + visual fit 15%)"
    decisions.decide(ctx, "design", "style pack", options, chosen=chosen, rule=rule,
                     note=("recent reels used: " + ", ".join(recent[:3])) if recent else "no recent reels")
    return chosen


GL_SECONDS = 0.7  # length of a GPU transition


def usable_transitions(names: list[str], gl_on: bool, gl_have: set[str]) -> list[str]:
    """The pack's transitions minus GPU ones that are switched off or not downloaded."""
    out = [n for n in names if not n.startswith("gl:") or (gl_on and n[3:] in gl_have)]
    return out or ["crossfade"]


def plan_motion(ctx, pack_id: str, scenes: list[dict], seed_text: str, gl_on: bool = False,
                gl_have: set[str] | None = None) -> list[dict]:
    """Choose entrance / transition / emphasis per scene from the pack.

    Run 16 alternated two moves (slam, split, slam, split ...) because the only rule was "not
    the same as the previous scene". Now a move used in the last ``window`` scenes is not
    allowed at all (window = 2 when the pack has 3+ moves for that slot, else 1), and the
    variety points fall by 35 for every earlier use in the reel, so all of the pack's moves
    get used before any comes back.
    """
    p = pack(pack_id)
    seed = int(hashlib.md5(seed_text.encode("utf-8")).hexdigest()[:8], 16)
    plan = []
    history: dict[str, list[str]] = {"enter": [], "transition": [], "emphasis": []}
    for i, sc in enumerate(scenes):
        chosen = {}
        for slot in ("enter", "transition", "emphasis"):
            if slot == "transition" and i == 0:
                chosen[slot] = "cut"  # the first scene has nothing to transition from
                continue
            prefs = p[slot] if slot != "transition" else usable_transitions(p[slot], gl_on, gl_have or set())
            window = min(2, len(prefs) - 1)
            recent = history[slot][-window:] if window else []
            options = []
            for rank, name in enumerate(prefs):
                pref = 100 - 18 * rank                                   # the pack's favourites first
                variety = max(0, 100 - 35 * history[slot].count(name))   # spread every move over the reel
                jitter = ((seed >> ((i * 3 + rank) % 24)) & 7) * 2       # small, deterministic variation
                pts, br = decisions.parts(pack_preference=(pref, 0.55), variety=(variety, 0.35),
                                          shuffle=(jitter * 6, 0.10))
                blocked = name in recent
                options.append(decisions.option(
                    name, pts, br, rejected=blocked,
                    why=(f"used in the last {window} scene(s)" if blocked else MOTION[slot].get(name, ""))))
            allowed = [o for o in options if not o["rejected"]] or options
            best = max(allowed, key=lambda o: o["points"])
            chosen[slot] = best["name"]
            history[slot].append(best["name"])
            if slot == "enter":
                decisions.decide(ctx, "motion", f"scene {i} title entrance", options, chosen=best["name"],
                                 rule=f"pack preference 55% + variety 35% + shuffle 10%; nothing from the "
                                      f"last {window} scene(s)", detail_lines=2)
        plan.append({"scene": i, **chosen})
    return plan


def css_vars(pack_id: str, theme_colors: list[str], accent: str) -> dict:
    """CSS custom properties for the pack (theme colours are used by packs with palette 'theme')."""
    p = pack(pack_id)
    c = dict(p["colors"])
    if p["palette"] == "theme":
        c.update({"c1": theme_colors[0], "c2": theme_colors[1 % len(theme_colors)],
                  "c3": theme_colors[2 % len(theme_colors)], "accent": accent})
    return {
        "--bg": c["bg"], "--ink": c["ink"], "--muted": c["muted"], "--accent": c["accent"],
        "--c1": c.get("c1", "#7c3aed"), "--c2": c.get("c2", "#ec4899"), "--c3": c.get("c3", "#0ea5e9"),
        "--font-head": p["fonts"]["head"], "--font-body": p["fonts"]["body"], "--font-num": p["fonts"]["num"],
        "--head-weight": str(p["head_weight"]), "--head-case": "uppercase" if p["uppercase"] else "none",
    }


LIGHT_PACKS = ("editorial-light", "paper-tutorial")  # light pages: photos get a white tint


def style_spec(pack_id: str, theme_colors: list[str], accent: str) -> dict:
    """The ``style`` block of the composition that reel.js reads."""
    p = pack(pack_id)
    pack_id = pack_id if pack_id in PACKS else "neon-data"
    families = [first_family(p["fonts"][k]) for k in ("head", "body", "num")] + ["Noto Sans Devanagari"]
    return {"pack": pack_id, "vars": css_vars(pack_id, theme_colors, accent), "bg": p["bg"],
            "sketch": bool(p.get("sketch")), "light": pack_id in LIGHT_PACKS,
            "families": list(dict.fromkeys(families)), "fx": dict(p.get("fx") or {})}


LEAK_COLOURS = {"cool": ["#ff3df0", "#30d5ff"], "warm": ["#ffb37a", "#ff7a59"], "hot": ["#ffe600", "#ff5a1f"],
                "festive": ["#ffb703", "#ff4d8d"]}


# Grain is noise, and noise barely compresses. Measured on run 16 (1080x1920, CRF 19, 55 s):
# no grain 18.7 MB; 1-px grain at 0.08 changing every 2nd frame 153 MB; soft 4-px grain at 0.04
# held for 6 frames 32 MB. Instagram re-encodes uploads, so fine grain would be lost anyway.
GRAIN_PX = 4      # size of one grain in pixels (smoothly scaled)
GRAIN_HOLD = 6    # frames each grain pattern stays (5 patterns a second at 30 fps)


def fx_spec(pack_id: str, design: dict) -> dict:
    """After-effects for the browser: film grain, light leaks, vignette (Settings can override)."""
    fx = dict(pack(pack_id).get("fx") or {})
    grain = str(design.get("grain", "auto")).strip().lower()
    if grain not in ("auto", ""):
        try:
            fx["grain"] = max(0.0, min(0.3, float(grain)))
        except ValueError:  # a typo in Settings keeps the pack's grain
            pass
    if not design.get("light_leaks", True):
        fx["leaks"] = ""
    if not design.get("vignette", True):
        fx["vignette"] = 0.0
    return {"grain": float(fx.get("grain") or 0), "vignette": float(fx.get("vignette") or 0),
            "leaks": LEAK_COLOURS.get(fx.get("leaks") or "", []), "grain_px": GRAIN_PX, "grain_hold": GRAIN_HOLD}


def summary() -> list[dict]:
    """Packs for the dashboard and the Studio library tab."""
    return [{"id": k, "label": v["label"], "mood": v["mood"], "fonts": v["fonts"], "bg": v["bg"],
             "colors": v["colors"], "enter": v["enter"], "transition": v["transition"],
             "emphasis": v["emphasis"]} for k, v in PACKS.items()]


def first_family(stack: str) -> str:
    m = re.match(r"\s*'([^']+)'", stack)
    return m.group(1) if m else stack.split(",")[0].strip()

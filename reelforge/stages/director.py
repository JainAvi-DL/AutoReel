"""The director: the AI reviewer above the writer, the critic, the visual and the sound supervisors.

The writer drafts, the critic scores virality, the checks compare facts with the research,
the visual supervisor rejects wrong charts, the sound supervisor protects the voice. Each of
them looks at one part. The director looks at the whole reel, twice:

1. Story review (``review_script``), after the critic picks the winning script: does the reel
   keep the promise its hook makes, does every scene move one story forward, will a Hindi
   viewer follow it at first listen, is it fair and credible, is it different from the
   channel's recent reels? Points per criterion. A "revise" verdict sends the director's notes
   to the writer for one rewrite; the rewrite is kept only if it scores higher and passes the
   critic and the fact checks.
2. Edit review (``review_edit``), before rendering: what is on screen at every beat, how
   scenes change and what the sound does. It may ask for small changes from a fixed list
   (a beat card's words, another approved visual for a scene, fewer or more sound effects in a
   scene). Python checks every change before applying it: beat-card words must be words that
   are spoken in that beat, and a visual can only be swapped for one the supervisor approved.

Without an AI provider both reviews are skipped (logged), so a run never depends on them.
"""
from __future__ import annotations

import re

from .. import decisions, factcheck, llm, scoring, visuals
from ..sound import NOTE_GAIN

DEFAULTS = {"enabled": True, "min_score": 70, "rewrite": True, "edit_review": True, "provider": "auto"}
STORY_WEIGHTS = {"story_arc": 0.22, "hook_payoff": 0.20, "clarity": 0.18, "credibility": 0.18,
                 "originality": 0.10, "channel_fit": 0.12}
EDIT_WEIGHTS = {"visual_story": 0.30, "beat_variety": 0.25, "pacing": 0.15, "sound": 0.15, "mood_fit": 0.15}
MAX_CHANGES = 8
MAX_SWAP_LOSS = 12  # the director may prefer a visual for the story, but not one far below the planner's pick

STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {"type": "object", "properties": {k: {"type": "integer"} for k in STORY_WEIGHTS},
                   "required": list(STORY_WEIGHTS), "additionalProperties": False},
        "overall": {"type": "integer"},
        "verdict": {"type": "string", "enum": ["approve", "revise"]},
        "big_picture": {"type": "string", "description": "one or two sentences: what the reel is really about"},
        "notes": {"type": "array", "items": {"type": "string"}},
        "fixes": {"type": "array", "items": {"type": "string"}, "description": "concrete changes for the writer"},
    },
    "required": ["scores", "overall", "verdict", "big_picture", "notes", "fixes"],
    "additionalProperties": False,
}
EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {"type": "object", "properties": {k: {"type": "integer"} for k in EDIT_WEIGHTS},
                   "required": list(EDIT_WEIGHTS), "additionalProperties": False},
        "overall": {"type": "integer"},
        "notes": {"type": "array", "items": {"type": "string"}},
        "changes": {"type": "array", "items": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["beat_text", "swap_visual", "sfx"]},
                           "scene": {"type": "integer"}, "beat": {"type": "integer"},
                           "value": {"type": "string"}, "why": {"type": "string"}},
            "required": ["action", "scene", "beat", "value", "why"], "additionalProperties": False}},
    },
    "required": ["scores", "overall", "notes", "changes"],
    "additionalProperties": False,
}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("director") or {})}


def _provider(cfg: dict) -> str | None:
    p = str(settings(cfg).get("provider") or "auto").lower()
    return None if p == "auto" else p


def _ask(system: str, prompt: str, schema: dict, fallback, provider: str | None = None) -> tuple[dict, str]:
    """One AI call (a separate function so tests can replace it)."""
    return llm.ask_json(system=system, prompt=prompt, schema=schema, fallback=fallback, provider=provider)


def _weighted(scores: dict, weights: dict) -> tuple[float, list[dict]]:
    return decisions.parts(**{k: (float(scores.get(k, 0)), w) for k, w in weights.items()})


# ---------------------------------------------------------------- 1. story review

def review_script(ctx, topic: dict, script: dict, critic_review: dict, failed_checks: list[str],
                  recent_topics: list[str]) -> tuple[dict, str]:
    cfg = ctx.cfg
    ch = cfg.get("channel", {})

    def fallback():
        return {"scores": {k: int(critic_review.get("overall", 60)) for k in STORY_WEIGHTS},
                "overall": int(critic_review.get("overall", 60)), "verdict": "approve",
                "big_picture": "Director offline: the critic's score is used.", "notes": [], "fixes": []}

    lines = "\n".join(f"  {where}: {text}" for where, text in scoring.script_texts(script))
    notes = "\n".join(f"- {f.get('text', '')[:240]}" for f in ((topic.get("research") or {}).get("facts") or [])[:6])
    data, src = _ask(
        system=("You are the creative director of an Instagram Reels channel. The script writer wrote the "
                "script, a virality critic scored it and a fact checker compared it with the research notes. "
                "You look at the big picture the others miss: does the reel keep the promise of its hook, does "
                "every scene move ONE story forward, is the ending earned, will a viewer who speaks Hindi "
                "follow it at first listen, is the framing fair and credible (facts as facts, opinions with a "
                "name), is it different from the channel's recent reels, and does it fit the channel. Score "
                "each 0-100, calibrated: 85+ only for genuinely strong work. Approve when the reel is "
                "publishable; ask for 'revise' only for problems a viewer would notice. Fixes must be concrete "
                "changes the writer can make (which line, what instead). Names in the original trend or the "
                "research notes are real even if they are newer than your training data."),
        prompt=(f"Channel: {ch.get('niche')} · audience {ch.get('audience')} · language {ch.get('language')} · "
                f"tone {ch.get('tone')}\nTopic: {topic.get('topic')}\nAngle: {topic.get('angle', '')}\n"
                f"Original trend: {topic.get('source_trend') or 'n/a'}\n"
                f"Recent reels on this channel: {'; '.join(recent_topics[:10]) or 'none yet'}\n\n"
                f"SCRIPT:\n{lines}\n\nRESEARCH NOTES:\n{notes or '- none'}\n\n"
                f"CRITIC: {critic_review.get('overall')}/100, {critic_review.get('verdict')}; fixes it asked for: "
                f"{'; '.join((critic_review.get('fixes') or [])[:4]) or 'none'}\n"
                f"FACT CHECKS FAILED: {'; '.join(failed_checks[:5]) or 'none'}"),
        schema=STORY_SCHEMA, fallback=fallback, provider=_provider(cfg))
    pts, _ = _weighted(data["scores"], STORY_WEIGHTS)
    data["points"] = pts
    return data, src


def record_story(ctx, data: dict, src: str, label: str) -> None:
    pts, br = _weighted(data["scores"], STORY_WEIGHTS)
    decisions.decide(ctx, "director", f"story review ({label})", [
        decisions.option(data["verdict"], pts, br, why=data.get("big_picture", "")[:200]),
        decisions.option("approve" if data["verdict"] == "revise" else "revise", 0, rejected=True,
                         why="; ".join(data.get("fixes") or data.get("notes") or [])[:200] or "nothing to change")],
        chosen=data["verdict"], rule=f"director ({src}): story 22% + hook payoff 20% + clarity 18% + "
                                     "credibility 18% + originality 10% + channel fit 12%", detail_lines=2)
    for note in (data.get("notes") or [])[:3]:
        ctx.log(f"   director note: {note[:220]}")


# ---------------------------------------------------------------- 2. edit review

def _beat_words(words: list[str], times: list[tuple[float, float]], a: float, b: float) -> list[str]:
    return [w for w, (s, _e) in zip(words, times) if a - 0.05 <= s < b - 0.05]


def _picture(entry: dict | None, k: int) -> str:
    if not entry:
        return "title card"
    parts = [entry] + list(entry.get("alternates") or [])
    part = parts[k % len(parts)]  # reel.js cycles through the cards when there are more beats
    data = part.get("data") or {}
    text = data.get("text") or data.get("value") or data.get("label") or part.get("label", "")
    tag = "beat card" if part.get("beat_card") else part.get("kind")
    return f"{tag} '{str(text)[:40]}'" + (f" (repeats beat {k % len(parts)})" if k >= len(parts) else "")


def edit_summary(plan_scenes: list[dict], visual_plan: list[dict | None], beats: list, words: list[str],
                 times: list[tuple[float, float]], sfx: list[list], style_label: str) -> str:
    by_scene = {e["scene_index"]: e for e in visual_plan if e}
    out = [f"Style pack: {style_label}"]
    for i, ps in enumerate(plan_scenes):
        entry = by_scene.get(i)
        motion = ps.get("motion") or {}
        n_sfx = sum(1 for t, _ in sfx if ps["start"] - 0.1 <= t < ps["end"])
        current = (entry or {}).get("kind")
        options = sorted({f"{c['kind']} ({c.get('score')})" for c in (entry or {}).get("approved") or []
                          if c["kind"] != current})
        out.append(f"Scene {i} ({ps['kind']}, {ps['start']:.1f}-{ps['end']:.1f}s) title '{ps.get('title', '')}' · "
                   + (f"main visual {current} ({entry.get('score')} points) · " if entry else "")
                   + f"transition {motion.get('transition', '-')} · {n_sfx} sound effects"
                   + (f" · other approved visuals (planner points): {', '.join(options)}" if options else ""))
        for k, (a, b) in enumerate(beats[i] if i < len(beats) else []):
            out.append(f"   beat {k} ({a:.1f}-{b:.1f}s): {_picture(entry, k)} | said: "
                       f"{' '.join(_beat_words(words, times, a, b))[:110]}")
    return "\n".join(out)


def review_edit(ctx, topic: dict, summary: str) -> tuple[dict, str]:
    def fallback():
        return {"scores": {k: 70 for k in EDIT_WEIGHTS}, "overall": 70,
                "notes": ["Director offline: edit not reviewed."], "changes": []}

    data, src = _ask(
        system=("You are the director checking the edit of an Instagram Reel before it is rendered. You see, "
                "for every beat (3-4 s), what is on screen and the words spoken. Judge: do the pictures tell the "
                "story, does each beat show something new, do pacing and sound fit the mood of the style pack. "
                "Score each 0-100, calibrated. You may ask for at most 8 small changes, only these actions:\n"
                "- beat_text: the words of a beat card (2-4 words, ONLY words spoken in that beat, no new "
                "numbers), for beats 1+ that show a beat card or repeat the previous picture;\n"
                "- swap_visual: show another approved visual for the scene (value = its kind, from the list); "
                "only when it tells the story clearly better, never to a visual more than 12 planner points "
                "lower; a source page, number, chart, versus card or 3D model is worth keeping;\n"
                "- sfx: 'none', 'less' or 'more' sound effects in a scene (use beat 0).\n"
                "Change nothing that already works."),
        prompt=f"Topic: {topic.get('topic')}\n\nEDIT:\n{summary}",
        schema=EDIT_SCHEMA, fallback=fallback, provider=_provider(ctx.cfg))
    pts, _ = _weighted(data["scores"], EDIT_WEIGHTS)
    data["points"] = pts
    return data, src


def apply_edit(ctx, data: dict, visual_plan: list[dict | None], beats: list, words: list[str],
               times: list[tuple[float, float]], plan_scenes: list[dict]) -> tuple[list[dict], dict]:
    """Check and apply the director's changes. Returns (decision options, sound notes {scene: none|less|more})."""
    by_scene = {e["scene_index"]: e for e in visual_plan if e}
    options, notes = [], {}
    for ch in (data.get("changes") or [])[:MAX_CHANGES]:
        action, i, k = ch.get("action"), int(ch.get("scene", -1)), int(ch.get("beat", 0))
        value = str(ch.get("value", "")).strip()
        name = f"{action} scene {i}" + (f" beat {k}" if action == "beat_text" else "") + f": {value[:40]}"
        why, ok = ch.get("why", "")[:120], False
        entry = by_scene.get(i)
        if action == "sfx":
            if value in NOTE_GAIN and 0 <= i < len(plan_scenes):
                notes[i], ok = value, True
            else:
                why = f"rejected: '{value}' is not none/less/more"
        elif action == "swap_visual":
            pick = next((c for c in (entry or {}).get("approved") or [] if c["kind"] == value), None)
            if entry is None or pick is None:
                why = f"rejected: '{value}' is not an approved visual for scene {i}"
            elif pick["kind"] == entry["kind"]:
                why = "rejected: already shown"
            elif (pick.get("score") or 0) < (entry.get("score") or 0) - MAX_SWAP_LOSS:
                # Run 18: the director swapped a headline (79) for a concept of filler words (68.5).
                why = (f"rejected: {value} scores {pick.get('score')} vs {entry.get('score')} for "
                       f"{entry['kind']} (more than {MAX_SWAP_LOSS} points worse)")
            else:
                old = entry["kind"]
                for key in ("kind", "renderer", "label", "data", "source", "source_title", "fact"):
                    if key in pick:
                        entry[key] = pick[key]
                entry["alternates"] = [a for a in entry.get("alternates") or [] if a.get("kind") != pick["kind"]]
                entry["reason"] = f"director swapped {old} for {pick['kind']}: {why}"
                plan_scenes[i]["visual"] = entry.get("label")
                ok = True
        elif action == "beat_text":
            scene_beats = beats[i] if 0 <= i < len(beats) else []
            if entry is None or not (1 <= k < len(scene_beats)):
                why = f"rejected: scene {i} has no beat {k} with a card"
            else:
                spoken = _beat_words(words, times, *scene_beats[k])
                problem = _beat_text_problem(value, spoken)
                alts = entry.setdefault("alternates", [])
                slot = k - 1
                if problem:
                    why = f"rejected: {problem}"
                elif slot < len(alts) and not alts[slot].get("beat_card"):
                    why = f"rejected: beat {k} shows a {alts[slot].get('kind')}, not a beat card"
                elif slot > len(alts):
                    why = f"rejected: beat {k - 1} has no card yet"
                else:
                    card = {"kind": "headline", "renderer": "native", "label": "Beat card",
                            "data": {**visuals.headline_data(value), "beat": k}, "fact": " ".join(spoken),
                            "source": "", "source_title": "", "score": None, "beat_card": True, "by_director": True}
                    if slot < len(alts):
                        alts[slot] = card
                    else:
                        alts.append(card)
                    ok = True
        else:
            why = f"rejected: unknown action '{action}'"
        options.append(decisions.option(name, 100 if ok else 0, why=why, rejected=not ok))
    return options, notes


def _beat_text_problem(value: str, spoken: list[str]) -> str | None:
    """Why the director's beat words cannot be used, or None. Only words spoken in the beat."""
    words = re.findall(r"[\w'.+-]+", value)
    if not 1 <= len(words) <= 5:
        return "a beat card needs 1-5 words"
    said = {factcheck.stem(re.sub(r"[^\w.+-]", "", w.lower())) for w in spoken}
    said_low = " ".join(spoken).lower()
    for w in words:
        low = w.lower().strip(".")
        if any(ch.isdigit() for ch in low):
            if low not in said_low:
                return f"'{w}' is a number that is not spoken in this beat"
            continue
        if low in factcheck.STOP:
            continue
        if factcheck.stem(low) not in said:
            return f"'{w}' is not spoken in this beat"
    return None


def record_edit(ctx, data: dict, src: str, options: list[dict]) -> None:
    pts, br = _weighted(data["scores"], EDIT_WEIGHTS)
    applied = [o for o in options if not o["rejected"]]
    decisions.decide(ctx, "director", "edit review", [
        decisions.option("edit as planned" if not applied else f"{len(applied)} change(s)", pts, br,
                         why="; ".join(data.get("notes") or [])[:200]),
        decisions.option("no review", 0, rejected=True, why="the director must sign off on the edit")],
        rule=f"director ({src}): visual story 30% + beat variety 25% + pacing 15% + sound 15% + mood 15%",
        detail_lines=2)
    if options:
        decisions.decide(ctx, "director", "edit changes", options, chosen=[o["name"] for o in applied],
                         rule="applied only if Python's checks pass (spoken words, approved visuals)",
                         detail_lines=MAX_CHANGES)

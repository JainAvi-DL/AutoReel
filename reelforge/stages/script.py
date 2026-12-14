"""Stage 2 — Script writer. Produces a scene-by-scene reel script (hook -> body -> CTA)."""
from __future__ import annotations

import re

from .. import llm

HOOK_STYLES = ["question", "shocking-stat", "myth-buster", "you-wont-believe", "pov",
               "countdown", "secret-reveal", "challenge"]

SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "hook": {"type": "string", "description": "first spoken line, <= 12 words, stops the scroll"},
        "hook_on_screen": {"type": "string", "description": "big on-screen text for the first 2 s, <= 6 words"},
        "hook_style": {"type": "string", "enum": HOOK_STYLES},
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "narration": {"type": "string"},
                    "on_screen_text": {"type": "string", "description": "<= 5 words, punchy"},
                    "visual_keyword": {"type": "string", "description": "2-3 word stock-photo search term"},
                    "emoji": {"type": "string"},
                },
                "required": ["narration", "on_screen_text", "visual_keyword", "emoji"],
                "additionalProperties": False,
            },
        },
        "cta": {"type": "string", "description": "closing line that drives follows/comments/saves"},
        "loop_line": {"type": "string", "description": "optional final words that loop back into the hook"},
    },
    "required": ["hook", "hook_on_screen", "hook_style", "scenes", "cta", "loop_line"],
    "additionalProperties": False,
}


def word_count(s: dict) -> int:
    text = " ".join([s["hook"]] + [x["narration"] for x in s["scenes"]] + [s["cta"]])
    return len(text.split())


def full_narration(s: dict) -> str:
    parts = [s["hook"]] + [x["narration"] for x in s["scenes"]] + [s["cta"]]
    if s.get("loop_line"):
        parts.append(s["loop_line"])
    return " ".join(p.strip() for p in parts if p.strip())


def _content_words(text: str) -> list[str]:
    stop = {
        "the", "and", "for", "with", "from", "how", "why", "what", "does", "your", "this", "that",
        "into", "about", "under", "over", "are", "was", "were", "has", "have", "had", "its", "their",
        "our", "can", "could", "would", "should", "than", "then", "when", "where", "which", "while",
        "because", "between", "after", "before", "during", "each", "other", "some", "such", "only",
    }
    return [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]+", text) if w.lower() not in stop]


def _visual_keyword(topic: str) -> str:
    return " ".join(_content_words(topic)[:2]) or "science"


def _research_scenes(topic: dict) -> list[dict]:
    """Turn extracted research facts into scenes without calling an LLM."""
    facts = (topic.get("research") or {}).get("facts") or []
    scenes, seen = [], set()
    for fact in facts:
        text = (fact.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text)
        if len(words) < 7:
            continue
        scenes.append({
            "narration": text,
            "on_screen_text": " ".join(_content_words(text)[:4]).title() or "Key fact",
            "visual_keyword": _visual_keyword(topic["topic"]),
            "emoji": "💡",
        })
        if len(scenes) >= 4:
            break
    return scenes


def write(ctx, topic: dict, feedback: list[str] | None = None, previous: dict | None = None,
          provider: str | None = None) -> tuple[dict, str]:
    cfg = ctx.cfg
    ch = cfg["channel"]
    secs = cfg["script"]["target_seconds"]
    words = int(secs * 2.6)  # ~2.6 spoken words per second for an energetic voice
    min_scenes = max(1, min(12, int(cfg["script"].get("min_scenes", 4))))
    max_scenes = max(1, min(12, int(cfg["script"].get("max_scenes", 7))))
    if min_scenes > max_scenes:
        min_scenes, max_scenes = max_scenes, min_scenes

    def fallback():
        t = topic["topic"]
        researched = _research_scenes(topic)
        if len(researched) >= 2:
            return {
                "hook": "Here is the key idea, in plain English.",
                "hook_on_screen": "THE KEY IDEA 💡",
                "hook_style": "secret-reveal",
                "scenes": researched,
                "cta": "Follow for clear explanations, and save this for later.",
                "loop_line": "",
            }
        return {
            "hook": f"Nobody talks about this, but {t.lower()} will blow your mind.",
            "hook_on_screen": "WAIT FOR IT 🤯",
            "hook_style": "you-wont-believe",
            "scenes": [
                {"narration": f"Here's the thing about {t.lower()}. Most people have it completely wrong.",
                 "on_screen_text": "Most get it wrong", "visual_keyword": t.split()[0] if t else "mystery", "emoji": "🤔"},
                {"narration": f"{topic.get('angle', t)}. And the reason is simpler than you think.",
                 "on_screen_text": "The real reason", "visual_keyword": "science lab", "emoji": "🔬"},
                {"narration": "Scientists and engineers have been studying this for years, and the data keeps surprising them.",
                 "on_screen_text": "The data is wild", "visual_keyword": "data technology", "emoji": "📊"},
                {"narration": "Once you see it, you can never unsee it. Next time it happens, you'll know exactly why.",
                 "on_screen_text": "Now you know", "visual_keyword": "city night", "emoji": "💡"},
            ],
            "cta": "Follow for one mind-blowing fact every day, and send this to someone who needs to know.",
            "loop_line": "",
        }

    fb = ""
    if feedback:
        fb = ("\n\nA virality critic reviewed your previous draft and asked for these fixes — apply all of them:\n- "
              + "\n- ".join(feedback))
        if previous:
            fb += f"\n\nPrevious draft hook: {previous.get('hook')}"

    facts = (topic.get("research") or {}).get("facts") or []
    research_block = ""
    if facts:
        notes = "\n".join(f"- {f['text']} (source: {f['source']})" for f in facts[:8])
        research_block = ("\n\nRESEARCH NOTES (base factual claims on these notes; do not add unsupported "
                          f"statistics or sources):\n{notes}")

    data, src = llm.ask_json(
        system=("You write scripts for viral Instagram Reels. You know retention: a hook in the first "
                "1.5 seconds, a pattern interrupt every 3-5 seconds, one idea per scene, concrete numbers, "
                "no filler, no 'hey guys', and an ending that makes people comment, save, or rewatch. "
                "Every scene must teach something specific: a fact, mechanism, example or consequence. "
                "Never use empty hype such as 'most people have it completely wrong', 'the data is wild' "
                "or 'now you know' unless the scene also explains the actual information. Do not invent "
                "statistics, studies, sources or quotes; if a number is not known, give a concrete explanation "
                "instead. Every factual claim must be accurate; if unsure, phrase it carefully. "
                "When research notes are supplied, use them as the factual basis and do not add "
                "unsupported claims."),
        prompt=(f"Topic: {topic['topic']}\nAngle: {topic.get('angle', '')}\nWhy now: {topic.get('why_now', '')}\n"
                f"Channel niche: {ch['niche']}\nAudience: {ch['audience']}\nTone: {ch['tone']}\n"
                f"Language: {ch['language']}\n\n"
                f"Write a {secs}-second reel (~{words} spoken words total across hook, scenes and CTA), "
                f"{min_scenes}-{max_scenes} scenes.{research_block}{fb}"),
        schema=SCRIPT_SCHEMA, fallback=fallback, provider=provider)
    return data, src

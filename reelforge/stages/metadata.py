"""Stage 5 — Title, caption, hashtags and best posting time."""
from __future__ import annotations

import re

from .. import factcheck, llm
from .script import full_narration

META_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "short reel title / cover text, <= 60 chars"},
        "caption": {"type": "string", "description": "IG caption: hook line, 2-4 short lines of value, a question to drive comments"},
        "hashtags": {
            "type": "object",
            "properties": {
                "broad": {"type": "array", "items": {"type": "string"}},
                "niche": {"type": "array", "items": {"type": "string"}},
                "trending": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["broad", "niche", "trending"],
            "additionalProperties": False,
        },
        "keywords": {"type": "array", "items": {"type": "string"}, "description": "SEO keywords for IG search"},
    },
    "required": ["title", "caption", "hashtags", "keywords"],
    "additionalProperties": False,
}


def _clean_tag(t: str) -> str:
    t = re.sub(r"[^\w]", "", t.lstrip("#"))
    return f"#{t.lower()}" if t else ""


def run(ctx, topic: dict, script: dict, insights: dict) -> dict:
    ch = ctx.cfg["channel"]

    def fallback():
        # Topic words without filler ("uses", "every", "day"), so tags name the subject.
        words = list(dict.fromkeys(factcheck.terms(topic["topic"])))[:4]
        return {"title": topic["topic"][:60],
                "caption": f"{script['hook']}\n\n{script['scenes'][0]['narration']}\n\nDid you know this? Tell me in the comments 👇",
                "hashtags": {"broad": ["reels", "explore", "facts", "learn"],
                             "niche": ["sciencefacts", "techfacts", "didyouknow", "mindblown", "learnsomethingnew"],
                             "trending": words},
                "keywords": words}

    for s in ("Title", "Caption & keywords", "Hashtag mix"):
        ctx.step(s, "running", "writing…")
    system = ("You are an Instagram growth specialist. You write captions that boost watch-time and comments, "
              "and pick hashtags in a 3-tier mix (broad reach, niche community, trending/topic-specific). "
              "Instagram search is keyword-driven now, so put keywords naturally in the caption. "
              "Use only the numbers, years and currencies that the script uses, written the same way. "
              "The channel did not run any test or study: never write 'we tested', 'our research' or "
              "'I checked'; say who did it.")
    prompt = (f"Topic: {topic['topic']}\nNiche: {ch['niche']}\nAudience: {ch['audience']}\n"
              f"Script: {full_narration(script)}\n\n"
              "Write the title, caption (<= 600 chars, emojis welcome, end with a question), and hashtags: "
              "4 broad, 5 niche, 3-5 trending/topic. No banned or spammy tags.")
    data, src = llm.ask_json(system=system, prompt=prompt, schema=META_SCHEMA, fallback=fallback)
    problems = caption_problems(data, topic, script)
    if problems and src != "offline":
        # One rewrite with the exact problems; run 20's caption said "We tested" and "2014".
        ctx.log(f"Caption check: {problems[0][:160]}; asking for a corrected caption", "warn")
        fixed, src2 = llm.ask_json(
            system=system, schema=META_SCHEMA, fallback=lambda: data,
            prompt=prompt + "\n\nYour last caption had these problems; fix them:\n- " + "\n- ".join(problems)
            + f"\nLast caption: {data['caption']}")
        if src2 != "offline":
            again = caption_problems(fixed, topic, script)
            if len(again) < len(problems):
                data, problems = fixed, again
    if problems:
        ctx.log(f"Caption check: still {len(problems)} problem(s): {problems[0][:160]}", "warn")
    else:
        ctx.log("Caption check: numbers, years and wording match the script and research")

    tags = []
    for tier in ("trending", "niche", "broad"):
        for t in data["hashtags"][tier]:
            c = _clean_tag(t)
            if c and c not in tags:
                tags.append(c)
    tags = tags[:15]  # IG allows 30, but 8-15 relevant tags perform better
    best = insights.get("best_post_hours") or [19, 13, 9]
    ctx.step("Title", "done", data["title"][:28])
    ctx.step("Caption & keywords", "done", f"{len(data['caption'])} chars")
    ctx.step("Hashtag mix", "done", f"{len(tags)} tags")
    ctx.step("Best posting time", "done", ", ".join(f"{h}:00" for h in best[:3]))
    ctx.log(f"Title: {data['title']} · {len(tags)} hashtags via {src}")
    return {"title": data["title"], "caption": data["caption"], "hashtags": tags,
            "keywords": data["keywords"], "best_post_hours": best, "source": src, "problems": problems,
            "full_caption": f"{data['caption']}\n.\n.\n{' '.join(tags)}"}


def caption_problems(data: dict, topic: dict, script: dict) -> list[str]:
    """The script's fact checks applied to the title and caption. The caption may round
    ("over 300 cars" for 335), so plain counts are judged with their qualifiers; the
    script itself also counts as evidence, as it was already checked."""
    from .. import scoring

    labelled = [("title", data.get("title", "")), ("caption", data.get("caption", ""))]
    evidence_topic = {**topic, "research": {**(topic.get("research") or {}),
                                            "facts": list((topic.get("research") or {}).get("facts") or [])
                                            + [{"text": t} for _, t in scoring.script_texts(script)]}}
    return scoring.claim_problems(labelled, evidence_topic)


def add_credits(meta: dict, credits: list[str]) -> dict:
    """Append credit lines (needed only for CC BY assets such as the animated emoji)."""
    lines = [c for c in dict.fromkeys(credits) if c and c not in meta.get("caption", "")]
    if not lines:
        return meta
    caption = meta["caption"].rstrip() + "\n\n" + "\n".join(lines)
    return {**meta, "caption": caption, "credits": lines,
            "full_caption": f"{caption}\n.\n.\n{' '.join(meta.get('hashtags', []))}"}

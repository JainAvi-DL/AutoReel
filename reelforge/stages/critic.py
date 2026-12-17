"""Stage 3 — Virality critic.

Scores a script against (a) proven short-form retention principles and (b) THIS channel's
own historical performance, which is aggregated from the reels table (views/likes/shares
that you record from the dashboard). Low scores are sent back to the writer with fixes.
"""
from __future__ import annotations

import statistics
from collections import defaultdict

from .. import db, llm
from .script import full_narration, word_count

CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "object",
            "properties": {
                "hook_strength": {"type": "integer"},
                "retention": {"type": "integer"},
                "shareability": {"type": "integer"},
                "trend_timing": {"type": "integer"},
                "niche_fit": {"type": "integer"},
                "history_alignment": {"type": "integer"},
            },
            "required": ["hook_strength", "retention", "shareability", "trend_timing",
                         "niche_fit", "history_alignment"],
            "additionalProperties": False,
        },
        "overall": {"type": "integer", "description": "0-100 weighted overall virality score"},
        "verdict": {"type": "string", "enum": ["approve", "revise", "reject"]},
        "predicted_views": {"type": "string", "description": "e.g. '5k-20k'"},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "fixes": {"type": "array", "items": {"type": "string"}, "description": "specific, actionable edits"},
        "reasoning": {"type": "string"},
    },
    "required": ["scores", "overall", "verdict", "predicted_views", "strengths", "fixes", "reasoning"],
    "additionalProperties": False,
}


def history_insights() -> dict:
    rows = db.q("SELECT * FROM reels WHERE status='published' AND views IS NOT NULL")
    if not rows:
        return {"cold_start": True, "published_with_metrics": 0}

    def eng(r):
        v = max(r["views"] or 0, 1)
        return ((r["likes"] or 0) + 2 * (r["comments"] or 0) + 3 * (r["shares"] or 0) + 3 * (r["saves"] or 0)) / v

    def agg(key):
        g = defaultdict(list)
        for r in rows:
            g[r[key] or "unknown"].append(r["views"] or 0)
        return {k: {"avg_views": int(statistics.mean(v)), "n": len(v)} for k, v in g.items()}

    by_hour = defaultdict(list)
    for r in rows:
        if r["published_at"]:
            import datetime as dt
            by_hour[dt.datetime.fromtimestamp(r["published_at"]).hour].append(r["views"] or 0)
    best_hours = sorted(by_hour, key=lambda h: statistics.mean(by_hour[h]), reverse=True)[:3]

    ranked = sorted(rows, key=lambda r: r["views"] or 0, reverse=True)
    dur = defaultdict(list)
    for r in rows:
        b = "<25s" if (r["duration"] or 0) < 25 else "25-40s" if (r["duration"] or 0) <= 40 else ">40s"
        dur[b].append(r["views"] or 0)
    return {
        "cold_start": False,
        "published_with_metrics": len(rows),
        "median_views": int(statistics.median([r["views"] or 0 for r in rows])),
        "avg_engagement_rate": round(statistics.mean(eng(r) for r in rows), 4),
        "by_category": agg("category"),
        "by_hook_style": agg("hook_style"),
        "by_duration": {k: int(statistics.mean(v)) for k, v in dur.items()},
        "best_post_hours": best_hours,
        "top_hooks": [{"hook": r["hook"], "views": r["views"]} for r in ranked[:5]],
        "worst_hooks": [{"hook": r["hook"], "views": r["views"]} for r in ranked[-3:]],
    }


def review(ctx, topic: dict, script: dict, insights: dict, provider: str | None = None) -> tuple[dict, str]:
    secs = ctx.cfg["script"]["target_seconds"]
    wc = word_count(script)

    def fallback():
        # Heuristic scorer used offline: rewards short hooks, right length, numbers, CTA, history.
        hook_words = len(script["hook"].split())
        hook = 85 if hook_words <= 12 else 65
        if "?" in script["hook"] or any(c.isdigit() for c in script["hook"]):
            hook += 5
        target = secs * 2.6
        retention = int(max(40, 90 - abs(wc - target) / target * 100))
        share = 75 if any(w in script["cta"].lower() for w in ("send", "share", "tag", "save")) else 60
        hist = 60
        if not insights.get("cold_start"):
            hs = insights["by_hook_style"].get(script["hook_style"])
            if hs:
                hist = min(95, int(50 + 40 * hs["avg_views"] / max(insights["median_views"], 1) / 2))
        scores = {"hook_strength": min(hook, 95), "retention": retention, "shareability": share,
                  "trend_timing": int(topic.get("trend_strength", 50)), "niche_fit": int(topic.get("niche_fit", 60)),
                  "history_alignment": hist}
        overall = int(0.25 * scores["hook_strength"] + 0.25 * scores["retention"] + 0.15 * scores["shareability"]
                      + 0.15 * scores["trend_timing"] + 0.1 * scores["niche_fit"] + 0.1 * scores["history_alignment"])
        fixes = []
        if hook_words > 12:
            fixes.append("Cut the hook to 12 words or fewer.")
        if abs(wc - target) > target * 0.2:
            fixes.append(f"Adjust length to ~{int(target)} words (currently {wc}).")
        if not any(c.isdigit() for c in full_narration(script)):
            fixes.append("Add one concrete number or statistic.")
        verdict = "approve" if overall >= ctx.cfg["critic"]["min_score"] else "revise"
        lo = 1000 * max(1, overall // 10)
        return {"scores": scores, "overall": overall, "verdict": verdict,
                "predicted_views": f"{lo // 1000}k-{lo * 4 // 1000}k", "strengths": ["clear structure"],
                "fixes": fixes, "reasoning": "Offline heuristic score (AI provider unavailable)."}

    scenes = "\n".join(f"  {i + 1}. [{s['on_screen_text']}] {s['narration']}" for i, s in enumerate(script["scenes"]))
    facts = (topic.get("research") or {}).get("facts") or []
    research_block = ""
    if facts:
        notes = "\n".join(f"- {f['text']} (source: {f['source']})" for f in facts[:8])
        research_block = f"RESEARCH NOTES:\n{notes}\n\n"
    data, src = llm.ask_json(
        system=("You are a ruthless short-form virality analyst. You predict how an Instagram Reel will "
                "perform BEFORE it is made, using retention science and the creator's own historical data. "
                "Be calibrated: most reels are average; reserve 85+ for genuinely exceptional scripts. "
                "Do not approve a script that is generic, information-free, or could be pasted unchanged onto "
                "an unrelated topic. Require every scene to add a specific fact, explanation or example. "
                "Flag any factual claim that looks wrong or unsupported as a fix. Flag opinions stated as "
                "facts (moral or legal judgements, sweeping claims) and ask for a question or a named source. "
                "The script must be written in the channel's language; if it is not, the verdict is revise. "
                "Check every number, year, version and currency against the research notes: one that is "
                "not in the notes, or has another currency, is a factual problem to fix. The channel never "
                "runs the tests it reports, so 'humne test kiya' or 'we tested' must be fixed to name who "
                "did. The trend and its source page are newer than your training data: a product, model or "
                "event named in the original trend or the notes is real even if you have never heard of "
                "it; do not call it a hallucination. Do judge whether a research note is about a different "
                "subject that only shares a word with the topic, and say so in the reasoning; but judge the "
                "SCRIPT: notes about another subject are a research problem, not a reason to revise a script "
                "that does not use them. 'revise' means a viewer would notice a problem (a wrong fact, a "
                "confusing scene, a broken promise); a script scoring 80+ with only polish left is 'approve'."),
        prompt=(f"Topic: {topic['topic']} (category: {topic.get('category')}, trend strength "
                f"{topic.get('trend_strength')}, why now: {topic.get('why_now')})\n"
                f"Original trend: {topic.get('source_trend') or 'n/a'} {topic.get('url') or ''}\n"
                f"Target length: {secs}s; script has {wc} words. "
                f"Channel language: {ctx.cfg.get('channel', {}).get('language', 'English')}.\n\n"
                f"HOOK ({script['hook_style']}): {script['hook']}\nHOOK TEXT: {script['hook_on_screen']}\n"
                f"SCENES:\n{scenes}\nCTA: {script['cta']}\nLOOP: {script.get('loop_line', '')}\n\n"
                f"{research_block}"
                f"CHANNEL HISTORY (aggregated from past published reels):\n{insights}\n\n"
                "Score each dimension 0-100. If history is cold_start, score history_alignment from "
                "general short-form benchmarks. Verdict: approve when the script is publishable with no "
                "major factual or structural problems, even if minor polish is possible; revise only "
                "for major issues that need another draft; reject if the topic itself won't work. "
                "Do not withhold approval just to request minor wording changes. Give concrete fixes "
                "the writer can apply."),
        schema=CRITIC_SCHEMA, fallback=fallback, provider=provider)
    return data, src

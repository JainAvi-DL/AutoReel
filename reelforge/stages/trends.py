"""Stage 1 — Trend discovery.

Pulls live signals from several free sources plus optional Ollama web search, then asks the
configured LLM to turn raw headlines into reel-worthy topic angles that fit the channel's niche.
"""
from __future__ import annotations

import datetime as dt
import random

import feedparser
import requests

from .. import config, db, llm

UA = {"User-Agent": "ReelForge/1.0 (trend research bot)"}
TIMEOUT = 12


def _google_trends(geo: str) -> list[dict]:
    feed = feedparser.parse(f"https://trends.google.com/trending/rss?geo={geo}")
    out = []
    for i, e in enumerate(feed.entries[:20]):
        traffic = e.get("ht_approx_traffic", "") or ""
        out.append({"source": "google_trends", "title": e.title,
                    "score": 100 - i * 3, "url": e.get("link", ""), "extra": traffic})
    return out


def _reddit() -> list[dict]:
    # Reddit blocks anonymous JSON for many clients; the public RSS feed is more reliable.
    out = []
    for sub in ("popular", "technology", "science", "todayilearned"):
        try:
            r = requests.get(f"https://www.reddit.com/r/{sub}/top/.rss?t=day&limit=8",
                             headers={"User-Agent": "Mozilla/5.0 (ReelForge trend reader)"}, timeout=TIMEOUT)
            r.raise_for_status()
            for i, e in enumerate(feedparser.parse(r.content).entries[:8]):
                out.append({"source": f"reddit/{sub}", "title": e.title,
                            "score": 80 - i * 6, "url": e.get("link", "")})
        except Exception:
            continue
    return out


def _hackernews() -> list[dict]:
    ids = requests.get("https://hacker-news.firebaseio.com/v0/topstories.json", timeout=TIMEOUT).json()[:12]
    out = []
    for i in ids:
        it = requests.get(f"https://hacker-news.firebaseio.com/v0/item/{i}.json", timeout=TIMEOUT).json() or {}
        if it.get("title"):
            out.append({"source": "hackernews", "title": it["title"],
                        "score": min(100, it.get("score", 0) / 10), "url": it.get("url", "")})
    return out


def _wikipedia() -> list[dict]:
    day = dt.datetime.utcnow() - dt.timedelta(days=1)
    url = f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/{day:%Y/%m/%d}"
    arts = requests.get(url, headers=UA, timeout=TIMEOUT).json()["items"][0]["articles"]
    skip = ("Main_Page", "Special:", "Wikipedia:", "Portal:", "File:", "Help:")
    out = []
    for a in arts:
        if a["article"].startswith(skip):
            continue
        out.append({"source": "wikipedia", "title": a["article"].replace("_", " "),
                    "score": min(100, a["views"] / 20000),
                    "url": "https://en.wikipedia.org/wiki/" + a["article"]})
        if len(out) >= 15:
            break
    return out


def _ollama_web() -> list[dict]:
    """Niche-targeted current web results via Ollama's Web Search API."""
    from .. import ollama_web

    if not config.load().get("trends", {}).get("ollama_web", True):
        return []
    if not ollama_web.available():
        return []
    niche = config.load()["channel"]["niche"]
    try:
        results = ollama_web.search(f"latest {niche} news and trends", max_results=8)
    except Exception:
        return []
    out = []
    for i, result in enumerate(results):
        title = result.get("title", "")
        if not title:
            continue
        out.append({"source": "ollama_web", "title": title, "score": 90 - i * 5,
                    "url": result.get("url", ""), "extra": result.get("content", "")[:200]})
    return out


SOURCES = {"google_trends": _google_trends, "reddit": _reddit,
           "hackernews": _hackernews, "wikipedia": _wikipedia,
           "ollama_web": _ollama_web}

EVERGREEN = [
    "Why your phone battery dies faster in winter", "The AI that can read your mind from brain scans",
    "How GPS uses Einstein's relativity every day", "The deepest hole humans ever dug",
    "Why airplanes don't fly in a straight line", "The tiny animal that survives in space",
    "How noise-cancelling headphones actually work", "The country with no mosquitoes",
    "Why you can't tickle yourself", "The chip smaller than a grain of rice that runs AI",
]

TOPIC_SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "angle": {"type": "string", "description": "the specific reel angle / hook idea"},
                    "category": {"type": "string"},
                    "source_trend": {"type": "string"},
                    "trend_strength": {"type": "integer", "description": "0-100"},
                    "niche_fit": {"type": "integer", "description": "0-100"},
                    "why_now": {"type": "string"},
                },
                "required": ["topic", "angle", "category", "source_trend",
                             "trend_strength", "niche_fit", "why_now"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["topics"],
    "additionalProperties": False,
}


def run(ctx) -> dict:
    cfg = ctx.cfg
    raw: list[dict] = []
    labels = {"google_trends": "Google Trends", "reddit": "Reddit", "hackernews": "Hacker News",
              "wikipedia": "Wikipedia", "ollama_web": "Ollama web search"}
    for name in cfg["trends"]["sources"]:
        fn = SOURCES.get(name)
        if not fn:
            continue
        lbl = labels.get(name, name)
        ctx.step(lbl, "running", "fetching…")
        try:
            items = fn(cfg["trends"]["geo"]) if name == "google_trends" else fn()
            raw += items
            ctx.step(lbl, "done" if items else "skipped", f"{len(items)} signals" if items else "blocked / empty")
            ctx.log(f"{name}: {len(items)} signals")
        except Exception as e:
            ctx.step(lbl, "failed", type(e).__name__)
            ctx.log(f"{name}: unavailable ({type(e).__name__})", "warn")

    # Skip topics we already made recently
    recent = {r["topic"].lower() for r in db.q("SELECT topic FROM reels WHERE created > ?",
                                               (db.now() - 14 * 86400,))}
    raw.sort(key=lambda x: x["score"], reverse=True)
    for t in raw[:60]:
        db.insert("trends", run_id=ctx.run_id, ts=db.now(), source=t["source"],
                  title=t["title"], score=t["score"], url=t.get("url", ""))

    n = cfg["trends"]["topics_per_run"]
    pool = raw[: cfg["trends"]["max_candidates"] * 3]
    ch = cfg["channel"]

    def fallback():
        # Without an AI provider we cannot judge niche fit, so do not mix unrelated
        # live headlines into the channel. Evergreen ideas are safer than generic
        # sports/politics/celebrity trends.
        picks = random.sample(EVERGREEN, k=min(n, len(EVERGREEN)))
        out = []
        for p in picks:
            if p.lower() in recent:
                continue
            out.append({"topic": p, "angle": f"The surprising truth about {p}",
                        "category": "evergreen", "source_trend": p,
                        "trend_strength": 40, "niche_fit": 60,
                        "why_now": "evergreen curiosity"})
            if len(out) >= n:
                break
        return {"topics": out}

    ctx.step("Dedupe & rank", "done", f"{len(raw)} signals · {len(recent)} recent skipped")
    ctx.step("AI topic selection", "running", "choosing angles…")
    listing = "\n".join(f"- [{t['source']}] {t['title']} (score {t['score']:.0f})" for t in pool)
    data, src = llm.ask_json(
        system=("You are a viral short-form content strategist. You turn today's trending signals "
                "into Instagram Reel topics that fit a creator's niche and will stop the scroll."),
        prompt=(f"Channel niche: {ch['niche']}\nAudience: {ch['audience']}\n"
                f"Already covered recently (avoid): {sorted(recent)[:30]}\n\n"
                f"Today's trending signals:\n{listing or '(no live signals — use evergreen high-curiosity ideas)'}\n\n"
                f"Pick the {n + 2} best reel topics. Prefer topics that are trending AND fit the niche. "
                "Only choose topics with a direct, specific connection to the channel niche; do not pick "
                "sports, politics, celebrity or general news just because it is popular. Return fewer topics "
                "rather than forcing a weak connection. Avoid tragedies, politics, and anything about private "
                "individuals. Rank best first."),
        schema=TOPIC_SCHEMA, fallback=fallback)
    topics = sorted(data["topics"], key=lambda t: t["trend_strength"] + t["niche_fit"], reverse=True)[:n]
    url_by_title = {t["title"].strip().lower(): t.get("url", "") for t in raw if t.get("url")}
    for topic in topics:
        topic["url"] = url_by_title.get(str(topic.get("source_trend", "")).strip().lower(), "")
    ctx.step("AI topic selection", "done", f"{len(topics)} topics · {src}")
    ctx.log(f"Selected {len(topics)} topics via {src}: " + " | ".join(t["topic"] for t in topics))
    return {"raw_count": len(raw), "topics": topics, "source": src,
            "top_signals": [{"source": t["source"], "title": t["title"], "score": round(t["score"])} for t in raw[:15]]}

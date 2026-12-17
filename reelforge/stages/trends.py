"""Stage 1 — Trend discovery.

Pulls live signals from several free sources plus optional Ollama web search, then asks the
configured LLM to turn raw headlines into reel-worthy topic angles that fit the channel's niche.
"""
from __future__ import annotations

import datetime as dt
import random
import time

import feedparser
import requests

from .. import config, db, decisions, factcheck, llm, scoring


def trend_link(topic: dict, raw: list[dict]) -> tuple[str, str]:
    """(url, trend title) of the signal a topic was written from, or ("", "").

    The model often rewrites the trend title it was given ("Rtings TV firmware cheating" for
    "Rtings discovers TV firmware mentioning their name, used to cheat during testing"), so an
    exact match failed in run 16 and research never read the real story. The best signal by
    shared key words (at least 2) is used instead.
    """
    with_url = [t for t in raw if t.get("url")]
    wanted = str(topic.get("source_trend", "")).strip().lower()
    for t in with_url:
        if t["title"].strip().lower() == wanted:
            return t["url"], t["title"]
    want = {factcheck.stem(w) for w in factcheck.terms(f"{topic.get('source_trend', '')} {topic.get('topic', '')}",
                                                         generic=False)}
    best, best_hits = None, 0
    for t in with_url:
        have = {factcheck.stem(w) for w in factcheck.terms(t["title"], generic=False)}
        hits = len(want & have)
        if hits > best_hits or (hits == best_hits and best is not None and t.get("score", 0) > best.get("score", 0)):
            best, best_hits = t, hits
    if best is not None and best_hits >= 2:
        return best["url"], best["title"]
    return "", ""

UA = {"User-Agent": "ReelForge/1.0 (trend research bot)"}
TIMEOUT = 12
SOURCE_SECONDS = 60  # a trend source that has not answered by then is skipped for this run


def _google_trends(geo: str) -> list[dict]:
    feed = feedparser.parse(f"https://trends.google.com/trending/rss?geo={geo}")
    out = []
    for i, e in enumerate(feed.entries[:20]):
        traffic = e.get("ht_approx_traffic", "") or ""
        # Every item's <link> is the feed itself (run 23 showed the RSS XML as the "source page").
        # The news article that made it trend is the real page; its headline says why.
        news_url = e.get("ht_news_item_url", "") or ""
        news = (e.get("ht_news_item_title", "") or "").strip()
        out.append({"source": "google_trends", "title": e.title, "score": 100 - i * 3,
                    "url": news_url if news_url.startswith("http") else "",
                    "extra": "; ".join(x for x in (traffic, f"news: {news}" if news else "") if x)})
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
    import concurrent.futures

    ids = requests.get("https://hacker-news.firebaseio.com/v0/topstories.json", timeout=TIMEOUT).json()[:12]

    def item(i):
        try:
            return requests.get(f"https://hacker-news.firebaseio.com/v0/item/{i}.json", timeout=TIMEOUT).json() or {}
        except (requests.RequestException, ValueError):
            return {}
    # 12 stories at once instead of one after another (one request each)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="hn") as pool:
        items = list(pool.map(item, ids))
    out = []
    for it in items:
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
    counts: dict[str, int] = {}  # signals per source, for the trends QA
    labels = {"google_trends": "Google Trends", "reddit": "Reddit", "hackernews": "Hacker News",
              "wikipedia": "Wikipedia", "ollama_web": "Ollama web search"}
    # All sources at once: the slowest one sets the time, not the sum (run 25: 22 + 7 + 170 + 13 s
    # one after another). Steps and logs stay on this thread, in the configured order.
    import concurrent.futures

    names = [n for n in cfg["trends"]["sources"] if SOURCES.get(n)]
    for name in names:
        ctx.step(labels.get(name, name), "running", "fetching…")
    started = time.time()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(names)), thread_name_prefix="trend")
    futures = {name: pool.submit(SOURCES[name], cfg["trends"]["geo"]) if name == "google_trends"
               else pool.submit(SOURCES[name]) for name in names}
    try:
        for name in names:
            lbl = labels.get(name, name)
            try:
                items = futures[name].result(timeout=max(1.0, SOURCE_SECONDS - (time.time() - started)))
                raw += items
                counts[name] = len(items)
                ctx.step(lbl, "done" if items else "skipped", f"{len(items)} signals" if items else "blocked / empty")
                ctx.log(f"{name}: {len(items)} signals")
            except Exception as e:
                counts[name] = 0
                why = "too slow" if isinstance(e, concurrent.futures.TimeoutError) else type(e).__name__
                ctx.step(lbl, "failed", why)
                ctx.log(f"{name}: unavailable ({why})", "warn")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    ctx.log(f"Trend sources: {sum(counts.values())} signals from {len(names)} sources in "
            f"{time.time() - started:.1f}s (fetched in parallel)")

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
    # A Google trend is only a search phrase ("mumbai temperature"); the news headline that
    # came with it says why people search it today, so the topic can answer that.
    listing = "\n".join(f"- [{t['source']}] {t['title']} (score {t['score']:.0f})"
                        + (f" | {t['extra'].split('news: ', 1)[1][:140]}" if "news: " in str(t.get("extra", "")) else "")
                        for t in pool)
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
                "individuals. Write each topic as something research can check: a fact, a 'how/why' "
                "explanation, or an open question. Never state an opinion, moral or legal judgement as fact "
                "(not 'X is a human right' or 'X is theft'; ask 'Should X be...?' or say who argues it). "
                "Copy `source_trend` exactly from the signal list. Rank best first."),
        schema=TOPIC_SCHEMA, fallback=fallback)
    # Points: the model's trend strength and niche fit, plus novelty against our last 30 reels.
    recent_topics = [r["topic"] for r in db.q("SELECT topic FROM reels ORDER BY id DESC LIMIT 30")]
    options = []
    for t in data["topics"]:
        pts, breakdown, why = scoring.topic_points(t, recent_topics)
        t["points"], t["points_breakdown"] = pts, breakdown
        options.append(decisions.option(t["topic"][:70], pts, breakdown, why=scoring.short(why, 140)))
    topics = sorted(data["topics"], key=lambda t: -t["points"])[:n]
    decisions.decide(ctx, "trends", "topics", options, chosen=[t["topic"][:70] for t in topics],
                     rule=f"top {n} by points (trend strength 45% + niche fit 35% + novelty 20%)",
                     note=f"candidates proposed by {src}", detail_lines=n + 2)
    for topic in topics:
        topic["url"], matched = trend_link(topic, raw)
        if matched and matched.strip().lower() != str(topic.get("source_trend", "")).strip().lower():
            ctx.log(f"Trend link for '{topic['topic'][:50]}': matched signal '{matched[:70]}' by key words")
    ctx.step("AI topic selection", "done", f"{len(topics)} topics · {src}")
    ctx.log(f"Selected {len(topics)} topics via {src}: " + " | ".join(t["topic"] for t in topics))
    return {"raw_count": len(raw), "topics": topics, "source": src, "source_counts": counts,
            "top_signals": [{"source": t["source"], "title": t["title"], "score": round(t["score"])} for t in raw[:15]]}

"""Browser-based research without an LLM API.

Uses the existing Playwright/Chromium install to read public pages. It does not
automate AI chat websites, bypass CAPTCHAs, or require search API keys.
"""
from __future__ import annotations

import re
from urllib.parse import quote_plus, urlparse

from . import ollama_web

SKIP_DOMAINS = (
    "reddit.com", "trends.google.com", "google.com", "youtube.com", "youtu.be",
    "twitter.com", "x.com", "facebook.com", "instagram.com", "tiktok.com",
)
JUNK = (
    "cookie", "privacy policy", "sign in", "subscribe", "javascript", "all rights reserved",
    "terms of use", "advertisement", "read more", "jump to", "retrieved from",
    "external links", "citation needed", "wikimedia", "click here",
)
EXPLAIN = (
    "because", "means", "causes", "allows", "uses", "converts", "affects", "helps",
    "results", "called", "requires", "produces", "works by", "depends on",
)
STOP = set(
    "the a an and or of to in on for with from how why what is are was were your you this that "
    "these those about into every actually does do can could would should it its their our"
    .split()
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _keywords(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-zA-Z][a-zA-Z0-9'-]+", text.lower())
            if w not in STOP and len(w) > 2]


def _sentences(text: str) -> list[str]:
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", _clean(text)):
        words = sentence.split()
        low = sentence.lower()
        if not 7 <= len(words) <= 45:
            continue
        if any(junk in low for junk in JUNK):
            continue
        if sum(ch.isalpha() for ch in sentence) < 25:
            continue
        out.append(sentence)
    return out


def _similarity(a: str, b: str) -> float:
    wa, wb = set(_keywords(a)), set(_keywords(b))
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _select_facts(text: str, topic: str, limit: int = 5) -> list[str]:
    """Extract short, explanatory sentences relevant to the topic."""
    terms = set(_keywords(topic))
    ranked = []
    for i, sentence in enumerate(_sentences(text)):
        low = sentence.lower()
        words = set(_keywords(sentence))
        overlap = len(terms & words)
        score = 2 * overlap
        score += sum(1 for marker in EXPLAIN if marker in low)
        score += 1 if any(ch.isdigit() for ch in sentence) else 0
        score += max(0.0, 1.0 - i / 60)
        if score > 1:
            ranked.append((score, sentence))

    selected: list[str] = []
    for _, sentence in sorted(ranked, key=lambda item: -item[0]):
        if any(_similarity(sentence, other) > 0.55 for other in selected):
            continue
        selected.append(sentence)
        if len(selected) >= limit:
            break
    return selected


def _safe_url(url: str) -> str | None:
    try:
        parsed = urlparse(url or "")
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        if any(domain in parsed.netloc.lower() for domain in SKIP_DOMAINS):
            return None
        return url
    except Exception:
        return None


def _page_text(page) -> str:
    for selector in ("article", "main", "[role=main]", "body"):
        try:
            text = page.locator(selector).first.inner_text(timeout=3000)
            if len(text) > 400:
                return _clean(text)[:25000]
        except Exception:
            pass
    return ""


def _wikipedia_result(page, query: str) -> tuple[str, str] | None:
    """Use Wikipedia's public search page in the browser, then return the top result."""
    url = "https://en.wikipedia.org/wiki/Special:Search?search=" + quote_plus(query)
    page.goto(url, wait_until="domcontentloaded", timeout=25000)
    links = page.locator(".mw-search-result-heading a").evaluate_all(
        "els => els.slice(0, 5).map(e => ({title: e.textContent, url: e.href}))"
    )
    if links:
        terms = set(_keywords(query))
        best = max(links, key=lambda link: len(terms & set(_keywords(link["title"]))))
        return _clean(best["title"]), best["url"]
    # Search may redirect straight to an article.
    if page.locator("#firstHeading").count():
        return _clean(page.locator("#firstHeading").first.inner_text()), page.url
    return None


def _research_topic(page, topic: dict, max_sources: int) -> dict:
    candidates: list[tuple[str, str]] = []
    source_url = _safe_url(topic.get("url", ""))
    if source_url:
        candidates.append((topic.get("source_trend") or topic["topic"], source_url))

    wiki = _wikipedia_result(page, topic["topic"])
    if wiki:
        candidates.append(wiki)

    sources, facts, seen = [], [], set()
    for title, url in candidates:
        if len(sources) >= max_sources:
            break
        if url in seen:
            continue
        seen.add(url)
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
            if response and response.status >= 400:
                continue
            text = _page_text(page)
            selected = _select_facts(text, topic["topic"], limit=5)
            if not selected:
                continue
            final_url = page.url
            sources.append({"title": title[:200], "url": final_url})
            facts.extend({"text": fact, "source": final_url, "source_title": title[:200]}
                         for fact in selected)
        except Exception:
            continue

    return {"sources": sources, "facts": facts[:10]}


def _research_ollama(topic: dict, max_sources: int) -> dict:
    """Collect facts through Ollama's Web Search/Fetch API."""
    sources, facts, seen = [], [], set()
    try:
        results = ollama_web.search(topic["topic"], max_results=max_sources)
    except Exception:
        return {"sources": sources, "facts": facts}

    for result in results:
        if len(sources) >= max_sources:
            break
        url = result.get("url", "")
        if not url or url in seen:
            continue
        seen.add(url)
        content = result.get("content", "")
        if len(content) < 400:
            try:
                content = ollama_web.fetch(url).get("content", "") or content
            except Exception:
                pass
        selected = _select_facts(content, topic["topic"], limit=5)
        if not selected:
            continue
        title = _clean(result.get("title") or url)[:200]
        sources.append({"title": title, "url": url})
        facts.extend({"text": fact, "source": url, "source_title": title} for fact in selected)
    return {"sources": sources, "facts": facts[:10]}


def _merge_research(primary: dict, secondary: dict, max_sources: int) -> dict:
    """Merge two research result sets, preserving order and removing duplicate URLs/facts."""
    sources, seen = [], set()
    for source in primary["sources"] + secondary["sources"]:
        if len(sources) >= max_sources:
            break
        if source["url"] in seen:
            continue
        sources.append(source)
        seen.add(source["url"])
    allowed = {source["url"] for source in sources}
    facts, seen_text = [], set()
    for fact in primary["facts"] + secondary["facts"]:
        if fact["source"] not in allowed or fact["text"] in seen_text:
            continue
        facts.append(fact)
        seen_text.add(fact["text"])
    return {"sources": sources, "facts": facts[:12]}


def enrich_topics(ctx, topics: list[dict]) -> list[dict]:
    """Add ``research`` notes to each topic. Returns the same list, enriched in place."""
    from playwright.sync_api import sync_playwright

    cfg = ctx.cfg.get("research", {})
    max_sources = max(1, int(cfg.get("max_sources_per_topic", 2)))
    use_ollama_web = cfg.get("ollama_web", True) and ollama_web.available()
    with sync_playwright() as pw:
        pw_browser = pw.chromium.launch(headless=cfg.get("headless", True))
        context = pw_browser.new_context(
            locale="en-US",
            user_agent="Mozilla/5.0 (compatible; ReelForgeResearch/1.0; +local research tool)",
        )
        page = context.new_page()
        try:
            for topic in topics:
                web = _research_ollama(topic, max_sources) if use_ollama_web else {"sources": [], "facts": []}
                browser_research = _research_topic(page, topic, max_sources)
                topic["research"] = _merge_research(web, browser_research, max_sources)
                source_count = len(topic["research"]["sources"])
                fact_count = len(topic["research"]["facts"])
                ctx.log(f"Research for '{topic['topic']}': {source_count} sources, {fact_count} facts")
        finally:
            pw_browser.close()
    return topics
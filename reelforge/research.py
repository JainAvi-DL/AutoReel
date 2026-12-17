"""Browser-based research without an LLM API.

Uses the existing Playwright/Chromium install to read public pages. It does not
automate AI chat websites, bypass CAPTCHAs, or require search API keys.
"""
from __future__ import annotations

import re
import time
from urllib.parse import quote_plus, urlparse

from . import factcheck, ollama_web

SKIP_DOMAINS = (
    "reddit.com", "trends.google.com", "google.com", "youtube.com", "youtu.be",
    "twitter.com", "x.com", "facebook.com", "instagram.com", "tiktok.com",
)
JUNK = (
    "cookie", "privacy policy", "sign in", "subscribe", "javascript", "all rights reserved",
    "terms of use", "advertisement", "read more", "jump to", "retrieved from",
    "external links", "citation needed", "wikimedia", "click here", "add languages",
    "view history", "from wikipedia, the free encyclopedia", "main article:", "edit source",
    "this article", "you can help", "is a stub", "see also", "arxiv:", "acknowledg",
    "star this repo",
)
DEFAULT_MIN_RELEVANCE = 0.45
MIN_REFERENCE_CHARS = 800  # a source page shorter than this is too thin to judge other pages by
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


_SENTENCE_SPLIT = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'”’)]))\s+(?=[\"“]?[A-Z0-9])")


def _sentences(text: str) -> list[str]:
    out = []
    text = re.sub(r"\.{2,}(?!\.)", ".", factcheck.strip_citations(_clean(text)))
    for sentence in _SENTENCE_SPLIT.split(text):
        sentence = sentence.strip()
        words = sentence.split()
        low = sentence.lower()
        if not 7 <= len(words) <= 45:
            continue
        if any(junk in low for junk in JUNK):
            continue
        if sum(ch.isalpha() for ch in sentence) < 25:
            continue
        if sentence[0].islower() or sentence[0] in "\"'”’),;:":
            continue  # a fragment cut from the middle of a quote or list
        if sentence.count('"') % 2 or sentence.count("“") != sentence.count("”"):
            continue  # unbalanced quotes: half of a quotation
        out.append(sentence)
    return out


def _similarity(a: str, b: str) -> float:
    wa, wb = set(_keywords(a)), set(_keywords(b))
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _select_facts(text: str, topic: str | dict, limit: int = 5, trusted: bool = False,
                  profile: dict | None = None) -> list[str]:
    """Extract short, explanatory sentences that are about the topic.

    A sentence must mention at least one topic anchor word. Only the trend's own source
    page (``trusted``) may contribute sentences that rely on context words alone.
    """
    profile = profile or factcheck.topic_profile(topic)
    ranked = []
    for i, sentence in enumerate(_sentences(text)):
        low = sentence.lower()
        topic_hits, trend_hits, context_hits = factcheck.fact_hits(profile, sentence)
        on_topic = factcheck.is_on_topic(profile, sentence)
        if not on_topic and not (trusted and (trend_hits or context_hits)):
            continue
        score = 3 * topic_hits + 2 * trend_hits + context_hits
        score += sum(1 for marker in EXPLAIN if marker in low)
        score += 1 if factcheck.best_number(sentence) else 0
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


_BLOCKS_JS = """root => Array.from(root.querySelectorAll(SELECTOR))
  .filter(e => !e.closest('nav, footer, header, aside, .reflist, .references, .navbox, .toc, .infobox, .hatnote, .mw-editsection'))
  .map(e => (e.innerText || '').trim())
  .filter(t => t.split(/\\s+/).length >= 5)"""


# The page's own summary. Run 21: arXiv keeps the abstract in a <blockquote> (only the
# "arXivLabs" footer was read), and a WebGL demo page had no text at all, so the trend's own
# pages gave no facts and the reel was built on a DDoS article.
_META_JS = """() => {
  const pick = n => { const m = document.querySelector(`meta[name="${n}"], meta[property="${n}"]`);
                      return m ? (m.getAttribute('content') || '').trim() : ''; };
  const abs = document.querySelector('blockquote.abstract, .abstract, #abstract, [class*=abstract]');
  return { title: document.title || '',
           summary: pick('citation_abstract') || (abs ? abs.innerText.replace(/^\\s*abstract:?\\s*/i, '') : '')
                    || pick('og:description') || pick('description') || pick('twitter:description') };
}"""


def page_summary(page) -> str:
    """The abstract or meta description of the page ('' if there is none)."""
    try:
        meta = page.evaluate(_META_JS) or {}
    except Exception:
        return ""
    summary = _clean(meta.get("summary", ""))
    return summary if len(summary.split()) >= 8 else ""


def _page_text(page) -> str:
    """Read the page as paragraph/list blocks so headings and menus don't merge into facts.

    Outside Wikipedia the page's abstract or meta description comes first: it is the page's
    own summary, and some pages (paper abstracts, JavaScript demos) have nothing else.
    """
    wiki = "wikipedia.org" in (page.url or "")
    roots = ["#mw-content-text .mw-parser-output"] if wiki else ["article", "main", "[role=main]", "body"]
    selector = "'p'" if wiki else "'p, li, blockquote'"
    summary = "" if wiki else page_summary(page)
    lead = (summary if summary[-1:] in ".!?" else summary + ".") + " " if summary else ""
    for root in roots:
        try:
            if not page.locator(root).count():
                continue
            blocks = page.locator(root).first.evaluate(_BLOCKS_JS.replace("SELECTOR", selector))
            blocks = [factcheck.strip_citations(b) for b in blocks]
            # the summary's own block ("Abstract: The loader...") is already the lead
            blocks = [_clean(b) for b in blocks]
            blocks = [b if b[-1:] in ".!?" else b + "." for b in blocks
                      if b and b not in summary and not (summary and summary in b and len(b) < 1.3 * len(summary))]
            text = _clean(lead + " ".join(blocks))
            if len(text) > 400:
                return text[:25000]
        except Exception:
            pass
    for selector in ("article", "main", "[role=main]", "body"):
        try:
            text = page.locator(selector).first.inner_text(timeout=3000)
            if len(text) > 400:
                return _clean(lead + text)[:25000]
        except Exception:
            pass
    return _clean(lead)  # a page with only its summary (a paper abstract, a demo's description)


def _wiki_queries(topic: dict) -> list[str]:
    """Search terms for Wikipedia: the topic, then the anchor words of the original trend."""
    queries = [topic["topic"]]
    profile = factcheck.topic_profile(topic)
    trend_words = factcheck.terms(factcheck.trend_title(topic))[:5]
    if trend_words:
        queries.append(" ".join(trend_words))
    anchor_words = factcheck.terms(topic["topic"])
    if anchor_words and len(anchor_words) < len(factcheck.terms(topic["topic"], generic=False)):
        queries.append(" ".join(anchor_words[:4]))  # topic without headline filler
    out, seen = [], set()
    for query in queries:
        key = query.lower().strip()
        if key and key not in seen and profile["anchors"]:
            seen.add(key)
            out.append(query)
    return out[:3] or [topic["topic"]]


def _wikipedia_result(page, query: str) -> tuple[str, str] | None:
    """Use Wikipedia's public search page in the browser, then return the top result."""
    url = "https://en.wikipedia.org/wiki/Special:Search?search=" + quote_plus(query)
    page.goto(url, wait_until="domcontentloaded", timeout=25000)
    links = page.locator(".mw-search-result-heading a").evaluate_all(
        "els => els.slice(0, 5).map(e => ({title: e.textContent, url: e.href}))"
    )
    if links:
        stems = factcheck.topic_profile(query)["anchors"]
        best = max(links, key=lambda link: sum(
            1 for s in stems if factcheck.has_term(s, link["title"].lower())))
        return _clean(best["title"]), best["url"]
    if "Special:Search" in page.url:
        return None  # no results: the search page itself is not a source
    # Search may redirect straight to an article.
    if page.locator("#firstHeading").count():
        return _clean(page.locator("#firstHeading").first.inner_text()), page.url
    return None


def _gate_page(profile: dict, title: str, url: str, text: str, trusted: bool,
               min_relevance: float, rejected: list[dict]) -> dict | None:
    """Return the relevance verdict when the page may be used, else record why it was rejected."""
    verdict = factcheck.page_relevance(profile, title, text, trusted=trusted)
    reason = None
    if not verdict["found"]:
        reason = "mentions none of the topic words"
    elif not verdict["enough_terms"]:
        reason = f"only shares '{verdict['found'][0]}' with the topic"
    elif verdict["score"] < min_relevance:
        reason = f"relevance {verdict['score']} < {min_relevance}"
    if reason:
        rejected.append({"title": title[:200], "url": url, "relevance": verdict["score"],
                         "reason": reason})
        return None
    return verdict


def _research_topic(page, topic: dict, max_sources: int,
                    min_relevance: float = DEFAULT_MIN_RELEVANCE) -> dict:
    profile = factcheck.topic_profile(topic)
    candidates: list[tuple[str, str, bool]] = []
    source_url = _safe_url(topic.get("url", ""))
    if source_url:
        candidates.append((topic.get("source_trend") or topic["topic"], source_url, True))

    for query in _wiki_queries(topic):
        try:
            wiki = _wikipedia_result(page, query)
        except Exception:
            wiki = None
        if wiki and all(wiki[1] != c[1] for c in candidates):
            candidates.append((wiki[0], wiki[1], False))

    seen, rejected, pages = set(), [], []
    for title, url, trusted in candidates:
        if url in seen:
            continue
        seen.add(url)
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
            if response and response.status >= 400:
                continue
            text = _page_text(page)
            final_url = page.url
        except Exception:
            continue
        verdict = _gate_page(profile, title, final_url, text, trusted, min_relevance, rejected)
        if verdict:
            pages.append({"title": title, "url": final_url, "text": text, "trusted": trusted, "verdict": verdict})
    return _facts_from_pages(pages, topic, profile, max_sources, rejected)


def sense_reference(pages: list[dict], topic: dict) -> tuple[str, bool]:
    """(text that background pages are judged by, whether it is short).

    The trend's own page when it has real text; otherwise the trend title, the topic, its angle
    and the page's summary. Run 21 judged pages against the most relevant Wikipedia article
    ("Temperature"), and a long general article shares words with almost anything: a page about
    robots with human brains passed. A short reference uses a stricter rule (factcheck.off_subject).
    """
    own = next((p for p in pages if p["trusted"]), None)
    if own is not None and len(own["text"]) >= MIN_REFERENCE_CHARS:
        extra = " ".join(str(topic.get(k) or "") for k in ("topic", "angle", "why_now"))
        return f"{own['text']} {extra} {factcheck.trend_title(topic)}", False
    # why_now says why the topic is timely ("high search interest", "high-performance web tech"),
    # not what it is about; in run 21 those words matched pages about heat stroke and DDoS.
    extra = " ".join(str(topic.get(k) or "") for k in ("topic", "angle"))
    return f"{own['text'] if own else ''} {extra} {factcheck.trend_title(topic)}", True


def trend_page_facts(page: dict, topic: dict) -> list[str]:
    """Facts from the trend's own page when no sentence passes the usual filter: its first
    sentences, else the trend title itself. The trend page is the story; it is never dropped."""
    sentences = _sentences(page["text"])[:3]
    if sentences:
        return sentences
    title = _clean(factcheck.trend_title(topic) or page.get("title", ""))
    return [title if title[-1:] in ".!?" else title + "."] if len(title.split()) >= 5 else []


def _facts_from_pages(pages: list[dict], topic: dict, profile: dict, max_sources: int,
                      rejected: list[dict]) -> dict:
    """Keep pages about the trend's subject, best first, and pull the facts from them."""
    reference, short = sense_reference(pages, topic)
    sources, facts = [], []
    for p in sorted(pages, key=lambda p: (not p["trusted"], -p["verdict"]["score"])):
        if len(sources) >= max_sources:
            break
        if not p["trusted"]:
            why = factcheck.off_subject(p["title"], p["text"], reference, profile, short=short)
            if why:
                rejected.append({"title": p["title"][:200], "url": p["url"], "relevance": p["verdict"]["score"],
                                 "reason": why})
                continue
        selected = _select_facts(p["text"], topic, limit=5, trusted=p["trusted"], profile=profile)
        if not selected and p["trusted"]:
            selected = trend_page_facts(p, topic)
        if not selected:
            rejected.append({"title": p["title"][:200], "url": p["url"], "relevance": p["verdict"]["score"],
                             "reason": "no sentence mentions the topic"})
            continue
        sources.append({"title": p["title"][:200], "url": p["url"], "relevance": p["verdict"]["score"],
                        "trusted": p["trusted"]})
        facts.extend({"text": fact, "source": p["url"], "source_title": p["title"][:200]} for fact in selected)
    return {"sources": sources, "facts": facts[:10], "rejected": rejected}


def _research_ollama(topic: dict, max_sources: int,
                     min_relevance: float = DEFAULT_MIN_RELEVANCE) -> dict:
    """Collect facts through Ollama's Web Search/Fetch API."""
    profile = factcheck.topic_profile(topic)
    sources, facts, seen, rejected = [], [], set(), []
    try:
        results = ollama_web.search(topic["topic"], max_results=max_sources)
    except Exception:
        return {"sources": sources, "facts": facts, "rejected": rejected}

    pages = []
    for result in results:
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
        title = _clean(result.get("title") or url)[:200]
        verdict = _gate_page(profile, title, url, content, False, min_relevance, rejected)
        if verdict:
            pages.append({"title": title, "url": url, "text": content, "trusted": False, "verdict": verdict})
    return _facts_from_pages(pages, topic, profile, max_sources, rejected)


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
    rejected = primary.get("rejected", []) + secondary.get("rejected", [])
    return {"sources": sources, "facts": facts[:12], "rejected": rejected[:10]}


def research_quality(research: dict) -> dict:
    """Summarise research strength so thin evidence can be flagged before approval."""
    sources = research.get("sources", [])
    facts = research.get("facts", [])
    numeric = sum(1 for fact in facts if factcheck.best_number(fact.get("text", "")))
    best = max((s.get("relevance", 0) for s in sources), default=0)
    if not facts:
        level, note = "none", "no relevant facts found; script relies on general knowledge"
    elif len(facts) < 3 or best < 0.6:
        level, note = "low", f"only {len(facts)} relevant fact(s) from {len(sources)} source(s)"
    else:
        level, note = "good", f"{len(facts)} facts from {len(sources)} source(s)"
    return {"level": level, "note": note, "sources": len(sources), "facts": len(facts),
            "numeric_facts": numeric, "best_relevance": best,
            "rejected_pages": len(research.get("rejected", []))}


def _record_pages(ctx, topic: dict, min_relevance: float) -> None:
    """Decision record: which pages were used for this topic, and the research points."""
    from . import decisions, scoring

    research = topic["research"]
    options, seen = [], set()

    def unique(name: str) -> str:
        base, n = name[:60] or "page", 2
        while name[:60] in seen or not name:
            name = f"{base} ({n})"
            n += 1
        seen.add(name[:60])
        return name[:60]

    chosen = []
    for s in research.get("sources", []):
        name = unique(s.get("title", ""))
        chosen.append(name)
        options.append(decisions.option(name, 100 * s.get("relevance", 0),
                                        why=("trend source page" if s.get("trusted") else "") + f" {s.get('url', '')}"))
    for r in research.get("rejected", []):
        options.append(decisions.option(unique(r.get("title", "")), 100 * r.get("relevance", 0),
                                        why=r.get("reason", ""), rejected=True))
    if options:
        decisions.decide(ctx, "research", f"pages for '{topic['topic'][:40]}'", options, chosen=chosen,
                         rule=f"page relevance ≥ {100 * min_relevance:.0f} and ≥2 topic words", detail_lines=5)
    pts, breakdown, why = scoring.research_points(research)
    research["points"] = {"points": pts, "breakdown": breakdown, "why": why}


def enrich_topics(ctx, topics: list[dict]) -> list[dict]:
    """Add ``research`` notes to each topic. Returns the same list, enriched in place."""
    from playwright.sync_api import sync_playwright

    cfg = ctx.cfg.get("research", {})
    max_sources = max(1, int(cfg.get("max_sources_per_topic", 2)))
    min_relevance = max(0.0, min(1.0, float(cfg.get("min_relevance", DEFAULT_MIN_RELEVANCE))))
    use_ollama_web = cfg.get("ollama_web", True) and ollama_web.available()
    headless = cfg.get("headless", True)
    # One browser per topic, all at once (research.parallel_topics, default 3): each topic reads
    # 3-4 pages, and pages mostly wait for the network, so 3 topics take about as long as one.
    workers = max(1, min(len(topics), int(cfg.get("parallel_topics", 3) or 1)))
    started = time.time()

    def one(topic: dict) -> dict:
        web = (_research_ollama(topic, max_sources, min_relevance) if use_ollama_web
               else {"sources": [], "facts": [], "rejected": []})
        with sync_playwright() as pw:  # Playwright's sync API needs its own instance per thread
            pw_browser = pw.chromium.launch(headless=headless)
            try:
                context = pw_browser.new_context(
                    locale="en-US",
                    user_agent="Mozilla/5.0 (compatible; ReelForgeResearch/1.0; +local research tool)",
                )
                browser_research = _research_topic(context.new_page(), topic, max_sources, min_relevance)
            finally:
                pw_browser.close()
        return _merge_research(web, browser_research, max_sources)

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="research") as pool:
        futures = [pool.submit(one, topic) for topic in topics]
        for topic, future in zip(topics, futures):
            try:
                topic["research"] = future.result()
            except Exception as e:  # one topic's browser failing must not cost the others
                topic["research"] = {"sources": [], "facts": [], "rejected": []}
                ctx.log(f"Research for '{topic['topic']}' failed ({type(e).__name__}: {str(e)[:120]})", "warn")
            quality = research_quality(topic["research"])
            topic["research"]["quality"] = quality
            _record_pages(ctx, topic, min_relevance)
            ctx.log(f"Research for '{topic['topic']}': {quality['sources']} sources, "
                    f"{quality['facts']} facts · quality {quality['level']} "
                    f"({quality['rejected_pages']} unrelated page(s) rejected)",
                    "info" if quality["level"] == "good" else "warn")
            for page_info in topic["research"].get("rejected", [])[:3]:
                ctx.log(f"  rejected '{page_info['title'][:60]}': {page_info['reason']}")
    ctx.log(f"Research: {len(topics)} topics in {time.time() - started:.1f}s ({workers} browsers at once)")
    return topics
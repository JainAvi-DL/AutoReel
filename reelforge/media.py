"""Free media for scenes: public-domain photos, the trend's own source page, and sound effects.

* Photos come from Openverse and Wikimedia Commons (CC0 and public domain; CC BY too when
  ``media.credit_photos`` is on, with the author credited in the caption) and NASA's image
  library (US-government works). Every pick gets points for relevance, size and portrait
  shape, and the decision is logged with the rejected options.
* ``screenshot_page`` captures the trend's source page (e.g. a GitHub repo) so a scene can
  show the real thing in a browser window.
* ``mix_sfx`` lays the project's generated sound effects (whoosh, pop, tick, ding, boom)
  under the voice at the moments the composition animates.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import wave
from pathlib import Path

import numpy as np

from . import config, decisions, factcheck, library

UA = {"User-Agent": "ReelForge/1.0 (local reel tool; free media search)"}
OPENVERSE = "https://api.openverse.org/v1/images/"
NASA = "https://images-api.nasa.gov/search"
SPACE_WORDS = {"space", "nasa", "satellite", "orbit", "planet", "mars", "moon", "rocket", "galaxy",
               "astronaut", "star", "telescope", "isro", "spacex", "comet", "asteroid", "earth", "sun"}
_last_call = [0.0]
HTTP_TIMEOUT = (5, 10)      # seconds to connect, seconds to read
CALL_LIMIT = 12.0           # hard cap per search, also covers a hanging DNS lookup
DOWN_SECONDS = 600          # a provider that failed to connect is skipped for 10 minutes
_down: dict[str, float] = {}


def provider_up(name: str) -> bool:
    return time.time() >= _down.get(name, 0.0)


def _guarded(search, query: str, limit: float = CALL_LIMIT) -> list[dict]:
    """Run one search with a hard time limit; a network failure switches the provider off for a while."""
    import concurrent.futures

    import requests

    name = search.__name__
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(search, query).result(timeout=max(0.5, min(CALL_LIMIT, limit)))
    except (concurrent.futures.TimeoutError, requests.ConnectionError, requests.Timeout):
        _down[name] = time.time() + DOWN_SECONDS
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _polite(min_gap: float = 1.05) -> None:
    """Openverse allows anonymous clients about one request per second."""
    wait = _last_call[0] + min_gap - time.time()
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()


# Free licences. CC0 and public domain need nothing; CC BY needs the author's name in the
# caption (credit_line). ShareAlike (BY-SA), NonCommercial (NC) and NoDerivatives (ND) are
# never used: they would put conditions on the whole reel.
NO_CREDIT = ("cc0", "pdm")
WITH_CREDIT = ("by",)
ALLOW_CREDIT = [True]  # media.credit_photos; set by find_photo


def needs_credit(item: dict) -> bool:
    lic = str(item.get("licence", "")).lower()
    return not (lic in NO_CREDIT or "public domain" in lic or lic.startswith("pd") or lic.startswith("nasa"))


def credit_line(item: dict) -> str:
    """'Photo: <title> by <author>, CC BY 2.0 (<page>)' for the caption, or '' when none is needed."""
    if not needs_credit(item):
        return ""
    title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:60]
    who = re.sub(r"\s+", " ", str(item.get("creator") or "unknown author")).strip()[:50]
    return (f"Photo: {title + ' by ' if title else ''}{who}, {item.get('licence_name') or item.get('licence')}"
            + (f" ({item['page']})" if item.get("page") else ""))


def search_openverse(query: str, limit: int = 12) -> list[dict]:
    import requests

    allowed = NO_CREDIT + (WITH_CREDIT if ALLOW_CREDIT[0] else ())
    _polite()
    r = requests.get(OPENVERSE, params={"q": query, "license": ",".join(allowed), "page_size": limit,
                                        "mature": "false"},
                     headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    out = []
    for x in r.json().get("results", []):
        if x.get("license") not in allowed:
            continue
        version = x.get("license_version") or ""
        out.append({"provider": "openverse", "url": x.get("url"), "title": x.get("title") or "",
                    "tags": [t.get("name", "") for t in x.get("tags") or []],
                    "width": x.get("width") or 0, "height": x.get("height") or 0,
                    "licence": x["license"].upper(),
                    "licence_name": (f"CC {x['license'].upper()} {version}".strip() if x["license"] in WITH_CREDIT
                                     else x["license"].upper()),
                    "page": x.get("foreign_landing_url") or "", "creator": x.get("creator") or ""})
    return out


COMMONS = "https://commons.wikimedia.org/w/api.php"


def commons_licence(meta: dict) -> tuple[str, str] | None:
    """(code, readable name) of a Commons file's licence when it is free enough, else None."""
    def val(key):
        return re.sub(r"<[^>]+>", "", str((meta.get(key) or {}).get("value", ""))).strip()
    code, name = val("License").lower(), val("LicenseShortName")
    low = f"{code} {name.lower()}"
    if re.search(r"(?:^|[\s-])(?:sa|nc|nd)(?:[\s-]|$)|fair use|non-free", low):
        return None
    if code in ("cc0", "pd") or code.startswith("pd") or "public domain" in low or low.startswith("cc0"):
        return "pdm", name or "Public domain"
    if re.match(r"cc-by-\d", code) or re.match(r"cc by \d", name.lower()):
        return ("by", name or code.upper()) if ALLOW_CREDIT[0] else None
    return None


def search_commons(query: str, limit: int = 12) -> list[dict]:
    """Wikimedia Commons photos (no key needed). Strong on places, buildings, science and history."""
    import requests

    r = requests.get(COMMONS, params={
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": limit, "prop": "imageinfo",
        "iiprop": "url|size|extmetadata", "iiurlwidth": 1280,
        "iiextmetadatafilter": "License|LicenseShortName|Artist|ObjectName|ImageDescription|Categories"},
        headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    out = []
    for page in ((r.json().get("query") or {}).get("pages") or {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        lic = commons_licence(meta)
        if not lic or not info.get("thumburl"):
            continue

        def text(key):
            return re.sub(r"<[^>]+>|\s+", " ", str((meta.get(key) or {}).get("value", ""))).strip()
        title = text("ObjectName") or re.sub(r"^File:|\.\w+$", "", page.get("title", ""))
        out.append({"provider": "commons", "url": info["thumburl"], "title": title[:160],
                    "tags": [c for c in text("Categories").split("|") if c][:20] + [text("ImageDescription")[:200]],
                    "width": info.get("width") or 0, "height": info.get("height") or 0,
                    "licence": lic[0].upper(), "licence_name": lic[1],
                    "page": info.get("descriptionurl") or "", "creator": text("Artist")[:80]})
    return out


def search_nasa(query: str, limit: int = 10) -> list[dict]:
    import requests

    r = requests.get(NASA, params={"q": query, "media_type": "image", "page_size": limit},
                     headers=UA, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    out = []
    for item in (r.json().get("collection", {}).get("items") or [])[:limit]:
        data = (item.get("data") or [{}])[0]
        link = next((l.get("href") for l in item.get("links") or [] if l.get("render") == "image"), None)
        if not link:
            continue
        out.append({"provider": "nasa", "url": link.replace("~thumb", "~medium"), "title": data.get("title", ""),
                    "tags": data.get("keywords") or [], "width": 1280, "height": 1280,
                    "licence": "NASA (public domain)", "page": f"https://images.nasa.gov/details/{data.get('nasa_id', '')}",
                    "creator": data.get("center", "")})
    return out


MIN_MATCH_WORDS = 2  # a photo must share two of the scene's key words (one if the query has one)

# Scans of old books (British Library, Internet Archive) are public domain and well tagged, so
# they match many queries: run 20 used a coyote drawing from "Report of an expedition..." for a
# "medical report" scene. They are never the photo a modern tech reel needs.
_BOOK_TITLE = re.compile(r"\bfrom\s+['\"‘“]|^image from page \d+|\bpage \d+ of\b", re.I)
_BOOK_TAGS = ("bookid", "bookyear", "bookauthor", "bookpublisher", "booksubject", "bookcontributor",
              "sysnum", "imagesfrombook", "bldigital", "british library")
_BOOK_SOURCES = ("flickr.com/photos/britishlibrary", "flickr.com/photos/internetarchivebookimages",
                 "flickr.com/photos/126377022@n07")


# Pictures that are mostly words (run 24 showed "Types of Cyberbullying" text over a gas mask for
# a PHP security scene): their text fights the reel's own titles and is usually off-topic.
TEXT_IMAGE = re.compile(r"\b(?:infographics?|posters?|flyers?|memes?|slides?|slideshow|screenshots?|banners?|"
                        r"logos?|quotes?|types? of|ways to|tips (?:for|to)|how to|guide to|cheat ?sheet|"
                        r"checklist|worksheet|leaflet|brochure|signage|"
                        # software has no photo, only screenshots (run 26: "9K iOS web browser protection"
                        # was a screen of a porn filter's search page)
                        r"(?:web )?browsers?|apps?|ios|android|software|websites?|dashboards?|plugins?|"
                        r"extensions?|login|homepage|user interface|gui)\b", re.I)


TEXT_TAGS = re.compile(r"\b(?:screenshots?|screen ?shots?|screencaps?|screen ?captures?|websites?|web ?pages?|"
                       r"infographics?|posters?|memes?)\b", re.I)
# Never in a reel: adult words (run 26's "web browser protection" photo was a screenshot of a porn
# filter's search page, the word visible on it) and children (privacy; a tech reel never needs them).
UNSAFE = re.compile(r"\b(?:porn\w*|nude|nudity|naked|sex\w*|xxx|erotic\w*|nsfw|gore|fetish\w*|"
                    r"child|children|kids?|bab(?:y|ies)|toddlers?|infants?|minors?|schoolgirls?|schoolboys?)\b", re.I)


def _photo_text(item: dict) -> str:
    return f"{item.get('title') or ''} {' '.join(str(t) for t in item.get('tags') or [])}"


def is_text_image(item: dict) -> bool:
    return bool(TEXT_IMAGE.search(item.get("title") or "") or TEXT_TAGS.search(_photo_text(item)))


def is_unsafe(item: dict) -> bool:
    return bool(UNSAFE.search(_photo_text(item)))


def is_book_scan(item: dict) -> bool:
    """A scanned illustration from an old book, not a photo."""
    tags = " ".join(str(t).lower() for t in item.get("tags") or [])
    page = str(item.get("page", "")).lower()
    creator = str(item.get("creator", "")).lower()
    return bool(_BOOK_TITLE.search(item.get("title") or "") or any(t in tags for t in _BOOK_TAGS)
                or any(s in page for s in _BOOK_SOURCES)
                or creator in ("british library", "internet archive book images"))


def photo_relevance(item: dict, query: str) -> tuple[int, int]:
    """(key words of the query found in the photo's title and tags, key words in the query)."""
    want = {factcheck.stem(w) for w in factcheck.terms(query, generic=False)}
    text = f"{item.get('title', '')} {' '.join(item.get('tags') or [])}"
    have = {factcheck.stem(w) for w in factcheck.terms(text, generic=False)}
    return len(want & have), len(want)


def photo_focus(item: dict, query: str) -> float:
    """How much of the photo's title is about the query (0-1). A long caption that mentions
    "a small television screen" in passing (run 16's cafe photo) scores low."""
    want = {factcheck.stem(w) for w in factcheck.terms(query, generic=False)}
    title = {factcheck.stem(w) for w in factcheck.terms(item.get("title", ""), generic=False)}
    if not title:
        return 0.5
    return min(1.0, len(want & title) / len(title) / 0.4)  # 40% of the title words = fully focused


def photo_points(item: dict, query: str) -> tuple[float, list[dict]]:
    hits, total = photo_relevance(item, query)
    w, h = item.get("width") or 0, item.get("height") or 0
    size = min(100.0, 100 * min(w, h) / 1080) if w and h else 40.0
    shape = 100.0 if h >= w else max(0.0, 100 - 60 * (w / max(h, 1) - 1))
    return decisions.parts(relevance=(100 * hits / max(1, total), 0.45), focus=(100 * photo_focus(item, query), 0.20),
                           size=(size, 0.20), portrait=(shape, 0.15))


def wikimedia_thumb(url: str, width: int = 1280, timeout=HTTP_TIMEOUT) -> str | None:
    """Commons serves full-size originals to tools with 429 'Too Many Requests'; its API gives a
    sized thumbnail that downloads normally. None if the URL is not a Commons file."""
    import requests
    from urllib.parse import unquote

    m = re.match(r"https://upload\.wikimedia\.org/wikipedia/commons/(?:thumb/)?\w/\w\w/([^/]+)", url)
    if not m:
        return None
    r = requests.get("https://commons.wikimedia.org/w/api.php",
                     params={"action": "query", "titles": "File:" + unquote(m.group(1)), "prop": "imageinfo",
                             "iiprop": "url", "iiurlwidth": width, "format": "json"},
                     headers=UA, timeout=timeout)
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    info = next(iter(pages.values()), {}).get("imageinfo") or [{}]
    return info[0].get("thumburl")


def download_photo(item: dict, path: Path, seconds: float = 25.0) -> None:
    """Save one free photo (Commons through its thumbnail API) within ``seconds``."""
    import requests

    seconds = max(1.0, seconds)
    url = item["url"]
    if "upload.wikimedia.org" in url and "/thumb/" not in url:  # Commons search already gives a thumbnail
        url = wikimedia_thumb(url, timeout=(min(HTTP_TIMEOUT[0], seconds), min(HTTP_TIMEOUT[1], seconds))) or url
    elif item["provider"] == "openverse":
        _polite()
    r = requests.get(url, headers=UA, timeout=(min(5.0, seconds), min(20.0, seconds)))
    r.raise_for_status()
    if not r.headers.get("content-type", "image/").startswith("image/"):
        raise ValueError(f"not an image ({r.headers.get('content-type')})")
    path.write_bytes(r.content)
    path.with_suffix(".json").write_text(json.dumps({**item, "downloaded_from": url}, indent=2), encoding="utf-8")


def context_hits(item: dict, context: str) -> int:
    """Words of ``context`` (what the reel is about) in a photo's title and tags."""
    want = {factcheck.stem(w) for w in factcheck.terms(context, generic=False)}
    text = f"{item.get('title', '')} {' '.join(item.get('tags') or [])}"
    return len(want & {factcheck.stem(w) for w in factcheck.terms(text, generic=False)})


def find_photo(ctx, query: str, scene_label: str, cache: Path, deadline: float | None = None,
               credit_ok: bool = True, min_side: int = 0, context: str = "") -> Path | None:
    """Best free photo for a scene keyword, or None. Logs every candidate with its points.

    ``deadline`` (a ``time.time()`` value) stops further searches once the reel's photo time
    budget is used up, so a slow or offline network can never hold up a run for long.
    ``credit_ok`` also allows CC BY photos (their credit goes into the caption); ``min_side``
    rejects photos whose shorter side is smaller (a photo card must not look pixelated).
    With ``context`` a photo must also share one of its words: run 22's hook searched "gemini
    titanium" (an AI model) and found a titanium sphere from NASA's Gemini spacecraft.
    """
    ALLOW_CREDIT[0] = bool(credit_ok)
    words = list(dict.fromkeys(factcheck.terms(query, generic=False)))
    context_words = factcheck.terms(context, generic=False)
    need = min(MIN_MATCH_WORDS, max(1, len(words)))
    candidates: list[dict] = []
    errors = []
    # Openverse matches every word, so "phone battery cold" can find nothing while
    # "phone battery" finds photos. Try the full query, then two-word pairs. A photo must
    # always share ``need`` key words with the full query: one shared generic word such as
    # "comparison" picked a Wikipedia screenshot for an atomic-clock scene in run 14.
    pairs = [f"{a} {b}" for k, a in enumerate(words) for b in words[k + 1:]] if len(words) > 2 else []
    queries = [query] + pairs[:2]
    usable_found = False
    for q in queries:
        if deadline is not None and time.time() > deadline:
            errors.append("photo time budget used up")
            break
        for search in ([search_nasa] if set(words) & SPACE_WORDS else []) + [search_openverse, search_commons]:
            if not provider_up(search.__name__):
                errors.append(f"{search.__name__}: skipped (failed to connect recently)")
                continue
            try:
                left = (deadline - time.time()) if deadline is not None else CALL_LIMIT
                candidates += _guarded(search, q, left)
            except Exception as e:
                errors.append(f"{search.__name__}: {type(e).__name__}")
        if any(photo_relevance(c, query)[0] >= need and not is_book_scan(c) and not is_text_image(c)
               and not is_unsafe(c)
               and not (min_side and 0 < min(c.get("width") or 0, c.get("height") or 0) < min_side)
               and not (context_words and context_hits(c, context) == 0)
               for c in candidates):
            usable_found = True
            break
    if not candidates:
        if errors:
            ctx.log(f"Free photos for '{query}': search failed ({', '.join(dict.fromkeys(errors))})", "warn")
        return None
    options, seen, names = [], set(), {}
    for c in candidates:
        if c["url"] in seen:
            continue
        seen.add(c["url"])
        pts, br = photo_points(c, query)
        hits, total = photo_relevance(c, query)
        c["points"] = pts
        name = f"{c['provider']}: {c['title'][:40] or c['url'][-30:]}"
        if name in names:  # two photos with the same title: keep their names apart
            name += f" #{len(options) + 1}"
        book = is_book_scan(c)
        texty = is_text_image(c)
        unsafe = is_unsafe(c)
        small = bool(min_side) and 0 < min(c.get("width") or 0, c.get("height") or 0) < min_side
        off = bool(context_words) and context_hits(c, context) == 0
        opt = decisions.option(name, pts, br,
                               why=(("book-scan illustration, not a photo · " if book else "")
                                    + ("a picture of text (poster, slide, screenshot) · " if texty else "")
                                    + ("adult or child content · " if unsafe else "")
                                    + (f"too small for a card (< {min_side}px) · " if small else "")
                                    + ("shares no word with the reel's subject · " if off else "")
                                    + f"{hits}/{total} key words · {c.get('licence_name') or c['licence']} "
                                      f"{c['page']}")[:160],
                               rejected=hits < need or book or texty or unsafe or small or off)
        options.append(opt)
        names.setdefault(opt["name"], c)
        if len(options) >= 24:
            break
    usable = [o for o in options if not o["rejected"]] if usable_found else []
    best = max(usable, key=lambda o: o["points"]) if usable else None
    decisions.decide(ctx, "media", f"photo for {scene_label} ('{query[:30]}')", options,
                     chosen=best["name"] if best else [],
                     rule=(f"free licences only (CC0, public domain{', CC BY with a caption credit' if credit_ok else ''}); "
                           f"must share {need} key word(s) with the scene"), detail_lines=3)
    if not best:
        return None
    # Download the best photo; if it fails (run 16: two Commons originals refused with 429),
    # try the next approved ones instead of giving up.
    failures = []
    for opt in sorted(usable, key=lambda o: -o["points"])[:3]:
        item = names[opt["name"]]
        path = cache / f"free_{hashlib.md5(item['url'].encode()).hexdigest()[:16]}.jpg"
        if path.exists():
            return path
        if deadline is not None and time.time() > deadline:
            failures.append("photo time budget used up")
            break
        try:
            download_photo(item, path, (deadline - time.time()) if deadline is not None else 25.0)
            if opt is not best:
                ctx.log(f"Free photo: used '{opt['name'][:50]}' because the better pick could not be downloaded")
            return path
        except Exception as e:
            failures.append(f"{opt['name'][:40]}: {type(e).__name__}")
    ctx.log(f"Free photo download failed ({'; '.join(failures)}); using the drawn background", "warn")
    return None


BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/126.0 Safari/537.36")
# Pages that are a wall, not the content: never show these in a reel.
BLOCKED_PAGE = re.compile(r"captcha|just a moment|access denied|verify you are (a )?human|enable javascript|"
                          r"are you a robot|403 forbidden|404 not found|page not found|sign in to continue",
                          re.I)
# Removes cookie/consent/newsletter pop-ups and sticky bars before the screenshot.
_CLEAN_JS = r"""() => {
  const vw = innerWidth, vh = innerHeight, words = /cookie|consent|gdpr|privacy|subscribe|newsletter|sign in|log in|accept/i;
  let removed = 0;
  for (const el of Array.from(document.querySelectorAll('body *'))) {
    const cs = getComputedStyle(el);
    if (cs.position !== 'fixed' && cs.position !== 'sticky') continue;
    const r = el.getBoundingClientRect(), area = (r.width * r.height) / (vw * vh);
    if (area > 0.25 || words.test(el.innerText || '') || (parseInt(cs.zIndex) || 0) > 999) { el.remove(); removed++; }
  }
  document.documentElement.style.overflow = 'auto'; document.body.style.overflow = 'auto';
  return { removed, title: document.title || '', text: (document.body.innerText || '').slice(0, 4000) };
}"""


FEED_URL = re.compile(r"/(?:rss|feed|atom)(?:[/?.]|$)|\.(?:rss|xml)(?:\?|$)|[?&]format=(?:rss|xml)", re.I)


def page_usable(title: str, text: str) -> tuple[bool, str]:
    """Is the captured page real content (not a captcha, error or consent wall)?"""
    if BLOCKED_PAGE.search(title or "") or BLOCKED_PAGE.search((text or "")[:600]):
        return False, "the page is a block/error/consent wall"
    if len((text or "").split()) < 60:
        return False, "the page has almost no readable text"
    return True, "readable page"


def screenshot_page(url: str, out: Path, width: int = 1080, max_height: int = 3200) -> dict | None:
    """Screenshot of the trend's source page (cut to ``max_height``), or None.

    Pop-ups and sticky bars are removed first, and pages that are a captcha, an error or
    almost empty are refused, so a reel never shows a wall instead of the content.
    """
    if not url or not url.startswith(("http://", "https://")):
        return None
    if FEED_URL.search(url):
        return {"refused": "a feed (RSS/XML), not a page", "url": url}
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": width, "height": 1400}, device_scale_factor=1,
                                        user_agent=BROWSER_UA, locale="en-US")
                page.set_default_timeout(15000)  # every step (evaluate, screenshot) gives up after 15 s
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
                try:  # run 22 caught the page with its hero video still a loading spinner
                    page.wait_for_load_state("networkidle", timeout=6000)
                except Exception:
                    pass
                page.wait_for_timeout(800)
                info = page.evaluate(_CLEAN_JS)
                ok, why = page_usable(info.get("title", ""), info.get("text", ""))
                if not ok:
                    return {"refused": why, "url": url, "title": info.get("title", "")}
                height = min(max_height, int(page.evaluate("document.documentElement.scrollHeight") or 1400))
                page.screenshot(path=str(out), clip={"x": 0, "y": 0, "width": width, "height": height},
                                full_page=True, type="jpeg", quality=82)
            finally:
                browser.close()
    except Exception as e:
        return {"refused": f"could not open the page ({type(e).__name__})", "url": url}
    if not out.exists():
        return None
    from PIL import Image

    with Image.open(out) as im:
        w, h = im.size
    return {"src": out.resolve().as_uri(), "url": url, "width": w, "height": h,
            "title": info.get("title", "")[:120]}


# ---------------------------------------------------------------- sound effects

def _load_mono(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        raw = w.readframes(w.getnframes())
        ch = w.getnchannels()
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    return a.reshape(-1, ch).mean(axis=1) if ch > 1 else a


def sfx_events(comp: dict) -> list[tuple[float, str, float]]:
    """(time, sound, gain) for the moments the composition animates."""
    events: list[tuple[float, str, float]] = []
    for i, sc in enumerate(comp.get("scenes", [])):
        s = float(sc["start"])
        trans = (sc.get("motion") or {}).get("transition", "crossfade")
        if i == 0:
            events.append((s + 0.02, "boom", 0.9))
        elif trans != "cut":
            events.append((max(0.0, s - 0.08), "swish" if trans in ("whip", "flash", "wipe") else "whoosh", 0.7))
        vis = sc.get("visual") or {}
        kind = vis.get("kind")
        if kind == "number_card":
            events.append((s + 0.15, "pop", 0.8))
        elif kind == "terminal":
            text_len = sum(len(l) + 3 for l in (vis.get("data") or {}).get("lines", [])[:5])
            dur = min(2.2, 0.03 * text_len + 0.3)
            for k in range(int(dur / 0.09)):
                events.append((s + 0.15 + k * 0.09, "tick", 0.35))
        elif kind in ("headline", "map", "concept", "bar_chart", "table", "timeline", "process", "source_page",
                      "versus", "model3d", "photo", "cta"):
            events.append((s + 0.2, "pop", 0.45))
        if sc.get("kind") == "cta":
            events.append((s + 0.25, "ding", 0.6))
    return events


def mix_sfx(voice_wav: Path, out_wav: Path, comp: dict, volume: float = 0.35) -> int:
    """Write ``out_wav`` = voice + sound effects. Returns the number of sounds placed."""
    with wave.open(str(voice_wav)) as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        return 0
    sr, ch = params.framerate, params.nchannels
    voice = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, ch) / 32768
    total = max(len(voice), int(float(comp.get("duration", 0)) * sr) + sr)
    mix = np.zeros((total, ch), dtype=np.float32)
    mix[:len(voice)] = voice
    cache: dict[str, np.ndarray] = {}
    placed = 0
    for t, name, gain in sfx_events(comp):
        path = library.sfx_path(name)
        if path is None:
            continue
        if name not in cache:
            snd = _load_mono(path)
            if sr != library.SR:  # resample by interpolation if the voice uses another rate
                x = np.linspace(0, len(snd) - 1, int(len(snd) * sr / library.SR))
                snd = np.interp(x, np.arange(len(snd)), snd).astype(np.float32)
            cache[name] = snd
        snd = cache[name]
        a = int(t * sr)
        b = min(total, a + len(snd))
        if a >= total or b <= a:
            continue
        mix[a:b] += (snd[: b - a] * gain * volume)[:, None]
        placed += 1
    peak = float(np.max(np.abs(mix))) or 1.0
    if peak > 0.98:  # never clip: scale down instead
        mix *= 0.98 / peak
    with wave.open(str(out_wav), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((mix * 32767).astype(np.int16).tobytes())
    return placed

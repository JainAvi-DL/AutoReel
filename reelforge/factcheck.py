"""Shared text checks for research and the visual planner.

Everything here is deterministic (no LLM): topic term matching, page relevance,
citation stripping and number sanity. Research uses it to reject unrelated pages and
facts; the visual planner uses it to match facts to scenes and to pick numbers that
are safe to put on screen.
"""
from __future__ import annotations

import re

STOP = set(
    "the a an and or of to in on for with from how why what is are was were your you this that "
    "these those about into every actually does do can could would should it its their our be been "
    "being by as at but not no if so than then there here they them he she his her we us i my me "
    "who whom which when where while will just also very much many more most such only own same "
    "over under after before between through during each other some any all both few".split()
)
# Roman-letter Hindi function words. Without these, Hinglish scripts put "AGAR", "KYUKI"
# and "HISAAB" on screen as if they were key ideas (run 14).
HINGLISH_STOP = set("""
hai hain tha thi the ho hota hoti hote hoga hogi honge raha rahi rahe gaya gayi gaye
aur bhi toh to ya par pe se ko ka ki ke ne mein me mai nahi nahin mat na
agar kyuki kyunki kyonki isliye lekin magar phir fir jab tab jaise waise taaki
yeh ye woh wo vo yahi wahi kya kaise kyun kyon kab kahan kaun kitna kitni kitne
aap aapka aapki aapke apna apni apne hum hamara hamari mera meri tera teri unka unki unke
inka inki inke iska iski iske uska uski uske sab sabhi kuch koi bahut zyada jyada kam sirf bas
abhi ab wala wali wale liye saath baad pehle andar bahar upar neeche dono hisaab hisab
vajah wajah dwara karta karti karte karo karein kare karna karke karega karegi kar
sakta sakti sakte chahiye jayega jayegi jaata jaati jaate jata jati jate dekho dekhiye
door paas jaldi dheere chalte chalta chalti
isse usse inse unse jisse diya diye kiya kiye liya lena dena karna karne kardo kardiya kardi hua hui hue
tak wahan yahan jagah tarah kisi kisne itna itni utna utni ek bilkul gaye likhne likha likhte
""".split())  # "door" = far and "paas" = near in Hinglish (run 14 showed a DOOR box for "se door");
# "isse", "diya" made a "RESEARCHER · ISSE · DIYA" concept diagram in run 18
STOP |= HINGLISH_STOP
# Hindi grammar words that almost never appear in English text (run 17 was written in English
# for a Hindi channel: none of these words appeared in it).
HINDI_MARKERS = set("""
hai hain tha thi ho hota hoti hote raha rahi rahe ka ki ke ko se mein ne nahi nahin aur bhi toh
ye yeh woh wo kya kaise kyun kyuki kyunki agar lekin magar jab tab sab kuch aap aapka aapki aapke
hum hamara apna apni apne unka unki unke iska iski iske karta karti karte karo karein kar sakta
sakte chahiye wala wali wale liye saath baad pehle abhi ab bahut sirf matlab yani
""".split())


def hindi_share(texts: list[str]) -> float:
    """Share of words that are Hindi grammar words (Hinglish in Roman letters scores 0.2-0.4)."""
    words = [re.sub(r"[^a-z]", "", w.lower()) for t in texts for w in str(t).split()]
    words = [w for w in words if w]
    return sum(1 for w in words if w in HINDI_MARKERS) / len(words) if words else 0.0


# Moral or legal judgements stated as fact. Fine as a question or when someone is quoted.
OPINION_PATTERNS = [
    r"\b(?:is|are)\s+(?:a\s+)?(?:basic\s+|fundamental\s+|human\s+)+rights?\b",
    r"\b(?:is|are)\s+(?:theft|stealing|a\s+crime|illegal|a\s+scam|evil|immoral|fraud)\b",
    r"\b(?:should|must)\s+be\s+(?:banned|illegal|stopped|free|public)\b",
    r"\b(?:will|is\s+going\s+to)\s+(?:destroy|kill|end)\s+(?:humanity|everything|the\s+world|all\s+jobs)\b",
]


def opinions_as_fact(texts: list[str]) -> list[str]:
    """Statements of opinion written as fact ("Open-weight AI is a human right"), but not
    questions ("...a human right?") or quotes ("experts argue it is...")."""
    found = []
    for t in texts:
        for sentence in re.split(r"(?<=[.!])\s+", str(t or "")):
            if sentence.strip().endswith("?"):
                continue
            if re.search(r"\b(?:argue|argues|say|says|claim|claims|believe|believes|according to|"
                         r"kehte|maante|ka kehna|ke hisaab se)\b", sentence, re.I):
                continue
            for pat in OPINION_PATTERNS:
                m = re.search(pat, sentence, re.I)
                if m:
                    found.append(sentence.strip()[:90])
                    break
    return list(dict.fromkeys(found))
# Words that appear in almost any tech headline. They are kept for scene matching but
# never count as evidence that a page is about the topic.
GENERIC = set("""
new why how what breaking revolution revolutionary future secret secrets truth real big biggest best
worst top latest update updates news explained explain explains explaining guide tips trick tricks
fact facts tech technology technologies world people thing things way ways open source free fast
faster slow simple hidden inside behind really massive huge everyone internet online hackernews
hacker reddit google trends trend trending wikipedia viral video videos reel reels shorts uses use
used using make makes made making work works working get gets got need needs know knows think change
changes changing everything nothing something someone anyone less least even still today now year
years day days time times part first last next ever never always going goes show shows shown let
lets want wants can't don't doesn't isn't won't mind blowing mind-blowing insane crazy wild shocking
feel feels read reads type types built build builds see sees look looks run runs take takes give
gives find finds say says tell tells call calls keep keeps turn turns start starts stop stops try
tries come comes become becomes help helps happen happens matter matters actually finally
""".split())

# Two filler words that mean something specific together. They become one anchor term.
COMPOUNDS = (
    "open source", "source code", "machine learning", "deep learning", "big tech", "real time",
    "web search", "data center", "open weights", "free software", "dark web", "black hole",
    "time travel", "fast charging", "search engine", "social media", "tech debt",
)
COMPOUND_ALIASES = {"tech debt": ("technical debt", "technical-debt"), "open source": ("open-source",)}
CITATION_RE = re.compile(r"\[\s*(?:\d+|[a-z]|[ivx]+|citation needed|note \d+|nb \d+|edit)\s*\]", re.I)
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9']*")

# Order matters: a longer unit must come before its prefix ("m/s" before "m"), otherwise
# the regex stops at "m" and "/s" leaks into the label.
UNIT = (r"%|percent|×|x|times|μs/day|μs|ms|ns|milliseconds?|microseconds?|nanoseconds?|km/h|km/s|"
        r"m/s|mph|kmph|rpm|km|kg|"
        r"cm|mm|meters?|metres?|years?|months?|weeks?|days?|hours?|minutes?|seconds?|watts?|W|"
        r"GB/s|MB/s|Gbps|Mbps|GB|MB|TB|KB|GHz|MHz|°C|°F|trillion|billion|million|thousand|lakh|"
        r"crore|tokens?|parameters?|users?|m|s|k|B|M")
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
NUMBER_RE = re.compile(
    rf"(?P<cur>[$₹€£])?(?<![\w.,])(?P<num>{_NUM})(?![\d]|[.,]\d)(?P<plus>\+)?\s*"
    rf"(?P<unit>{UNIT})?(?![A-Za-z])", re.I)
VERSION_WORDS = set("""
version v python macos ios android windows chrome firefox node java gpt llama gemini claude ubuntu
debian fedora release build iphone pixel galaxy m chip rtx gtx ps xbox mac macbook air pro max ultra
deepseek qwen mistral phi gemma api sdk php ruby rust go swift kotlin level tier gen generation
""".split())
REFERENCE_WORDS = set("""
page pages pp p chapter chapters section sections figure fig table vol volume issue no number isbn
doi ref reference footnote appendix edition ed article
""".split())
MULTIPLIERS = {"x", "×", "times"}
BIG_WORDS = {"trillion", "billion", "million", "thousand", "lakh", "crore", "k", "b", "m"}


def strip_citations(text: str) -> str:
    """Remove Wikipedia-style footnote markers such as [27] or [citation needed]."""
    return re.sub(r"\s+", " ", CITATION_RE.sub("", text or "")).strip()


def stem(word: str) -> str:
    """A crude, dependency-free stem: plural removal plus a 7-letter prefix."""
    w = word.lower().strip("'")
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return w[:7]


def terms(text: str, generic: bool = True) -> list[str]:
    """Content words in order. ``generic=True`` also drops headline filler words."""
    out = []
    for token in _TOKEN_RE.findall(text or ""):
        low = re.sub(r"'s$", "", token.lower()).strip("'")
        letters = sum(ch.isalpha() for ch in low)
        if any(ch.isdigit() for ch in low) and letters < 3:
            continue  # v4, m5, 3d: version-like fragments
        if len(low) < 3 or low in STOP or (generic and low in GENERIC):
            continue
        out.append(low)
    return out


def has_term(term_stem: str, low_text: str) -> bool:
    """Prefix match on a word boundary; a two-word compound also matches with a hyphen."""
    pattern = r"[\s-]+".join(re.escape(part) for part in term_stem.split())
    return re.search(r"\b" + pattern, low_text) is not None


def compounds(text: str) -> list[str]:
    low = re.sub(r"[\s-]+", " ", (text or "").lower())
    return [c for c in COMPOUNDS if re.search(r"\b" + c + r"\b", low)]


def _unique_stems(words: list[str]) -> list[str]:
    seen, out = set(), []
    for word in words:
        s = stem(word)
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def trend_title(topic: dict) -> str:
    text = topic.get("source_trend") or ""
    text = re.sub(r"\((?:hacker ?news|reddit|google trends|wikipedia|ollama web)\)", " ", text, flags=re.I)
    return re.sub(r"^(?:hacker ?news|reddit|google trends|wikipedia)\s*:\s*", "", text.strip(), flags=re.I)


def topic_profile(topic: dict | str) -> dict:
    """Terms that a relevant page or fact must mention.

    ``topic`` anchors come from the chosen topic title, ``trend`` anchors from the
    original trend title, and ``context`` words from the angle (weaker evidence).
    """
    if isinstance(topic, str):
        topic = {"topic": topic}
    title = topic.get("topic", "")
    topic_anchors = compounds(title) + _unique_stems(terms(title))
    if not topic_anchors:
        topic_anchors = _unique_stems(terms(title, generic=False))
    trend = trend_title(topic)
    trend_anchors = (compounds(trend) + _unique_stems(terms(trend)))[:8]
    anchors = list(dict.fromkeys(topic_anchors + trend_anchors))
    context = [s for s in _unique_stems(terms(topic.get("angle", ""))) if s not in anchors][:12]
    return {"topic": topic_anchors, "trend": trend_anchors, "anchors": anchors, "context": context,
            "min_found": 2 if len(anchors) >= 3 else 1}


def _fraction(stems: list[str], low: str) -> float:
    if not stems:
        return 0.0
    return sum(1 for s in stems if has_term(s, low)) / len(stems)


def page_relevance(profile: dict, title: str, text: str, trusted: bool = False) -> dict:
    """Score 0-1 for how clearly a page is about the topic, with the evidence used."""
    low_title = (title or "").lower()
    low = (low_title + " " + (text or "")[:8000]).lower()
    coverage = max(_fraction(profile["topic"], low), _fraction(profile["trend"], low))
    title_hit = any(has_term(s, low_title) for s in profile["anchors"])
    context = _fraction(profile["context"], low)
    score = 0.55 * coverage + 0.30 * title_hit + 0.15 * context + (0.20 if trusted else 0.0)
    found = [s for s in profile["anchors"] if has_term(s, low)]
    enough = trusted or len(found) >= profile.get("min_found", 1)
    return {"score": round(min(score, 1.0), 2), "coverage": round(coverage, 2),
            "title_hit": title_hit, "found": found, "enough_terms": enough}


SENSE_MIN_SHARE = 0.25  # share of a page's main words that must also be on the trend's own page


def page_terms(title: str, text: str, k: int = 15) -> list[str]:
    """A page's main words: its k most frequent content stems (the title counts twice)."""
    import collections

    words = [stem(w) for w in terms(f"{title} {title} {(text or '')[:12000]}", generic=False)
             if len(w) >= 4 and not w.isdigit()]
    return [w for w, _ in collections.Counter(words).most_common(k)]


SENSE_SHORT_MIN_HITS = 2  # against a short reference: two of the page's main words must be in it
SENSE_SHORT_TERMS = 25  # main words looked at against a short reference


def _family(word_stem: str) -> str:
    """A word family for matching against few words: 'renderi' (rendering) ~ 'rendered'.
    Six letters; five gave false matches (interna ~ interest, cloudflare ~ cloud)."""
    return word_stem[:6] if len(word_stem) >= 7 else word_stem
# Two-word terms that describe a topic rather than name its subject ("real-time clouds" is about
# clouds), so a background page does not have to contain them.
DESCRIBING_COMPOUNDS = {"real time", "big tech"}


def off_subject(title: str, text: str, reference: str, profile: dict, short: bool = False) -> str | None:
    """Why a background page is about something else than the trend, or None.

    Word matches alone let in pages that only share a name: "Gemini Home Entertainment" (a
    horror web series) for Google's Gemini, the 2018 Turkish debt crisis for "tech debt", KITT
    for OpenPilot (runs 18-20). Measured on those runs' pages, the wrong ones had 13-20% of
    their main words on the trend's page and the useful ones 27-93%. A topic defined by a
    two-word term ("tech debt") also needs that term on the page.
    """
    ref = (reference or "").lower()
    low = f"{title} {(text or '')[:20000]}".lower()
    for comp in (c for c in profile.get("topic", []) if " " in c and c not in DESCRIBING_COMPOUNDS):
        variants = (comp,) + COMPOUND_ALIASES.get(comp, ())
        if not any(has_term(v, low) for v in variants):
            return f"different subject: it never says '{comp}'"
    if short:
        # Only the trend title, topic and angle to compare with (the trend page had little text).
        # A page named only with the topic's own words is its main article ("Temperature",
        # "Dynamic linker"); a name with other words can share one by chance ("Robots with
        # human brains" for human survival, "2018 Turkish debt crisis" for tech debt).
        name = [stem(w) for w in terms(title, generic=False)]
        if name and all(has_term(_family(w), ref) for w in name):
            return None
        top = page_terms(title, text, k=SENSE_SHORT_TERMS)
        hit = [w for w in top if has_term(_family(w), ref)]
    else:
        top = page_terms(title, text)
        hit = [w for w in top if has_term(w, ref)]
    if not top:
        return None
    share = len(hit) / len(top)
    if short:
        if len(hit) < SENSE_SHORT_MIN_HITS:
            missing = [w for w in top if w not in hit]
            return (f"different subject: {len(hit)} of its main words match the trend "
                    f"(it is about {', '.join(missing[:4])})")
        return None
    if share < SENSE_MIN_SHARE:
        missing = [w for w in top if w not in hit]
        return (f"different subject: only {share:.0%} of its main words are on the trend's page "
                f"(it is about {', '.join(missing[:4])})")
    return None


def fact_hits(profile: dict, sentence: str) -> tuple[int, int, int]:
    """Counts of topic anchors, trend-only anchors and context words in a sentence."""
    low = sentence.lower()
    topic = sum(1 for s in profile["topic"] if has_term(s, low))
    trend = sum(1 for s in profile["trend"] if s not in profile["topic"] and has_term(s, low))
    context = sum(1 for s in profile["context"] if has_term(s, low))
    return topic, trend, context


def is_on_topic(profile: dict, sentence: str) -> bool:
    """A fact must name the topic itself, or two words of the original trend."""
    topic, trend, _ = fact_hits(profile, sentence)
    return not profile["anchors"] or topic >= 1 or trend >= 2


_LABEL_LEAD = {"of", "the", "a", "an"}
# Verbs and fillers right after a number: "81.4% had at least one major error" gave the label
# "had" in run 20; skipping them gives "major error".
_LABEL_SKIP = _LABEL_LEAD | {"had", "has", "have", "were", "was", "are", "is", "got", "saw", "showed", "at",
                             "least", "most", "more", "one", "contained", "included", "reported",
                             # "$5 million in total damages" (run 25 labelled it "It sought")
                             "in", "worth"}
_PRONOUNS = {"it", "they", "we", "he", "she", "this", "that", "its", "their", "which", "who"}
WEAK_LABELS = {"as low", "as high", "as much", "as many", "as little", "as few", "low", "high", "as", "up",
               "only", "just", "nearly", "almost", "around", "about", "over", "under"}
_LABEL_STOP = {"per", "because", "since", "across", "via", "than", "like", "and", "or"}
COMPARATIVES = ("fewer", "less", "more", "higher", "lower", "faster", "slower", "cheaper", "better", "smaller",
                "larger", "bigger", "longer", "shorter", "stronger", "weaker", "hotter", "colder")


def _label_after(text: str, end: int) -> str:
    """The noun phrase right after a number: '17,458 labelled keystrokes over...'."""
    words = []
    for token in re.findall(r"[A-Za-z][A-Za-z'-]*|[,.;:!?()/]|\d+", text[end:end + 80]):
        if not token[0].isalpha():
            break
        low = token.lower()
        if not words and low in _LABEL_SKIP:
            continue
        if not words and low == "per":
            words.append(token)  # "500 tokens per second" keeps its rate
            continue
        if low in STOP or low in _LABEL_STOP:
            break
        words.append(token)
        if len(words) >= 3:
            break
    return " ".join(words)


def _label_before(text: str, start: int) -> str:
    chunk = re.split(r"[,.;:!?()/]", text[max(0, start - 70):start])[-1]
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]*", chunk)
             if w.lower() not in ("about", "around", "nearly", "approximately", "only", "just",
                                  "over", "under", "roughly", "almost", "up", "to")]
    words = words[-4:]
    while words and words[-1].lower() in STOP:
        words.pop()  # "satellites move at" -> "satellites move"
    if words and words[0].lower() in _PRONOUNS:
        return ""  # "It sought": a pronoun and a verb say nothing on a card
    return " ".join(words)


def numbers(text: str, include_years: bool = False) -> list[dict]:
    """Numbers that are safe to show on screen, best first.

    Rejected: footnotes ([27]), copyright/reference numbers, versions (Python 3.11,
    macOS 26.6.2, M5), years (unless ``include_years``), very long IDs, and bare
    numbers with no unit and no noun to label them.
    """
    text = text or ""
    found = []
    for m in NUMBER_RE.finditer(text):
        raw, unit = m.group("num"), (m.group("unit") or "")
        start, end = m.start("num"), m.end()
        before = text[max(0, start - 16):start].lower()
        adjacent = re.search(r"([a-z]+)[ \t]*$", before)  # the word directly before, no punctuation
        prev = adjacent.group(1) if adjacent else ""
        if text[max(0, start - 1):start] == "[" or text[m.end("num"):m.end("num") + 1] == "]":
            continue
        if "©" in before or "copyright" in before:
            continue
        if prev in REFERENCE_WORDS or prev in VERSION_WORDS or before.rstrip().endswith(("v", "#")):
            continue
        if re.search(r"[A-Za-z][-_]$", text[max(0, start - 2):start]):
            continue  # part of a name or code ("FTP-75" test cycle, "COVID-19"), not an amount
        if m.group("plus") and not unit and "." in raw:
            continue  # "Python 3.11+"
        digits = raw.replace(",", "").replace(".", "")
        if len(digits) > 9 and "," not in raw:
            continue
        value = float(raw.replace(",", ""))
        if value == 0:
            continue  # "Hotd0g is a 0 day" made a "0 day" key-number card in run 18
        is_year = (not unit and not m.group("cur") and "," not in raw and "." not in raw
                   and 1800 <= value <= 2100)
        if is_year and not include_years:
            continue
        if unit.lower() in ("m", "s", "k", "b", "w") and text[m.end("unit"):m.end("unit") + 1] == "-":
            continue
        # Counts, big numbers, multipliers and "130 ms of vibration" read best with the words
        # after the number; plain measurements ("satellites move at 3874 m/s") with the words before.
        # "16% fewer tool calls than Neon": the comparison after the number is what it measures
        # (run 22 labelled it "other Gemini models", the words before it).
        comparative = re.match(rf"\s+({'|'.join(COMPARATIVES)})\b", text[end:], re.I)
        after_first = (not unit or unit.lower() in BIG_WORDS | MULTIPLIERS or comparative
                       or re.match(r"\s+(?:of|per)\b", text[end:], re.I))
        if comparative:
            rest = _label_after(text, comparative.end() + end)
            label = f"{comparative.group(1)} {rest}".strip()
        elif after_first:
            label = _label_after(text, end) or (_label_before(text, start) if unit else "")
        else:
            label = _label_before(text, start) or _label_after(text, end)
        if label.lower() in WEAK_LABELS:
            label = _label_after(text, end) or label  # "as low as 40 MB CPU": "CPU", not "as low"
        if not unit and not is_year and not label:
            continue  # unlabelled number: nothing to explain it on screen
        score = 0.0
        if unit:
            score += 2.0
        if unit == "%" or unit.lower() in MULTIPLIERS | {"percent"} or m.group("cur"):
            score += 2.5
        if unit.lower() in BIG_WORDS:
            score += 1.0
        if "," in raw or value >= 100:
            score += 0.5
        if "." in raw:
            score += 0.3
        if label:
            score += 0.5
        if value < 10 and not unit:
            score -= 1.0
        if is_year:
            score -= 3.0
        found.append({"value": raw, "unit": unit, "currency": m.group("cur") or "",
                      "label": label[:60], "is_year": is_year, "score": round(score, 2),
                      "start": start})
    return sorted(found, key=lambda n: (-n["score"], n["start"]))


def best_number(text: str) -> dict | None:
    found = [n for n in numbers(text) if n["score"] >= 0.5]
    return found[0] if found else None


# ---------------------------------------------------------------- claims: numbers, years, currency

# Run 20 said Hinton spoke in 2014 (the notes: "ten years since", in a 2026 article: 2016).
# Run 18 showed "2 Billion Euro Fine" for a €1.84 billion (about $2 billion) fine, and said
# iOS "17.3" where the notes say 27.3. Every number the viewer hears or reads must be in the notes.
CURRENCY_WORDS = {"$": "USD", "dollar": "USD", "dollars": "USD", "usd": "USD", "€": "EUR", "euro": "EUR",
                  "euros": "EUR", "eur": "EUR", "₹": "INR", "rupee": "INR", "rupees": "INR", "rs": "INR",
                  "inr": "INR", "£": "GBP", "pound": "GBP", "pounds": "GBP", "gbp": "GBP"}
SCALE = {"thousand": 1e3, "hazaar": 1e3, "lakh": 1e5, "million": 1e6, "crore": 1e7, "billion": 1e9,
         "trillion": 1e12}
SCALE_ATTACHED = {"k": 1e3, "m": 1e6, "b": 1e9, "bn": 1e9, "mn": 1e6}  # only directly after the digits: 10M, 2bn
NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
NUMBER_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
                     "ninety": 90, "hundred": 100})
DURATION_WORDS = set("""saal saalon sal varsh mahine mahina mahino din dino hafte hafton ghante ghanta ghanton
minute minat years year months month weeks week days day hours hour decades decade""".split())
SHOWN_UNITS = set("km kg cm mm m gb mb tb kb ms ns mph kmph hz ghz mhz w kw mw fps rpm tops".split())
_CLAIM_RE = re.compile(
    rf"(?P<cur>[$₹€£])?\s?(?<![\w.,/])(?P<num>{_NUM})(?:(?P<att>k|m|b|bn|mn)(?![A-Za-z]))?(?![\d]|[.,]\d)(?P<plus>\+)?"
    rf"(?:\s*(?P<pct>%|percent|per cent|pratishat))?(?:\s*(?P<scale>thousand|hazaar|lakh|million|crore|billion|trillion)\b)?",
    re.I)
_CUR_AFTER = re.compile(r"^\s*(dollars?|usd|euros?|eur|rupees?|rs\b\.?|inr|pounds?|gbp)\b", re.I)
_CUR_BEFORE = re.compile(r"\b(usd|eur|inr|rs\.?|gbp)\s*$", re.I)
_OVER = re.compile(r"(?:\bover|\bmore than|\babove|\bat least|\bexceeding)\s*$", re.I)
_ABOUT = re.compile(r"(?:\bnearly|\balmost|\babout|\baround|\bapprox(?:imately)?|\broughly|\blagbhag|\bkareeb|~)\s*$",
                    re.I)
_UNDER = re.compile(r"(?:\bunder|\bless than|\bbelow|\bup to)\s*$", re.I)
_OVER_AFTER = re.compile(r"^\s*(?:se\s+(?:zyada|jyada|adhik|upar)|\+|or more|plus)\b", re.I)
_UNDER_AFTER = re.compile(r"^\s*(?:se\s+kam)\b", re.I)


def _words_to_digits(text: str) -> str:
    """'ten years since' -> '10 years since', so evidence written in words still counts."""
    return re.sub(r"\b(" + "|".join(NUMBER_WORDS) + r")\b",
                  lambda m: str(NUMBER_WORDS[m.group(1).lower()]), text or "", flags=re.I)


def claims(text: str) -> list[dict]:
    """Numbers a viewer would take as facts: years, percentages, amounts and counts.

    Skipped: versions (iOS 15), names and codes (COVID-19, 0-day, 24/7), footnotes, small
    counts below 10 ("3 steps"), and durations under 100 ("10 saal pehle": the notes often
    say "ten years" in words). Each claim: {raw, value (with million/billion applied),
    kind year|percent|value, currency, qualifier over|about|under|None}.
    """
    text = text or ""
    out = []
    for m in _CLAIM_RE.finditer(text):
        raw, start, end = m.group("num"), m.start("num"), m.end()
        before = text[max(0, start - 24):start]
        prev = (re.search(r"([A-Za-z]+)[ \t]*$", before.lower()) or [None, ""])[1]
        after = text[end:end + 24]
        if text[max(0, start - 1):start] == "[" or text[m.end("num"):m.end("num") + 1] == "]":
            continue
        if prev in VERSION_WORDS or prev in REFERENCE_WORDS or before.rstrip().endswith(("v", "#")):
            continue
        if re.search(r"[A-Za-z][-_:]$", text[max(0, start - 2):start]) or re.match(r"[-/][A-Za-z0-9]", after):
            continue  # FTP-75, arXiv:2612.23815, 0-day, 24/7, 1-on-1: part of a name or code, not an amount
        if re.search(r"\.\d{4,}$", raw):
            continue  # 2612.23815: a paper or document ID (run 21), not a measured value
        if re.match(r"[A-Za-z]", after) and not (m.group("att") or m.group("pct") or m.group("scale")):
            continue  # attached letters: 5G, H100
        if (raw + (m.group("att") or "")).lower() in COMMON_ALNUM:
            continue  # 4K, 8K: a resolution, not 4,000
        word_before = (re.search(r"([A-Za-z][\w-]*)[ \t]*$", before) or [None, ""])[1]
        if "." in raw and word_before[:1].isupper() and not (m.group("pct") or m.group("scale") or m.group("cur")):
            continue  # "OpenPilot 1.0", "Gemini 2.5": a version (but "Isme 81.4%" is a value)
        value = float(raw.replace(",", ""))
        pct = bool(m.group("pct"))
        scale = SCALE.get((m.group("scale") or "").lower()) or SCALE_ATTACHED.get((m.group("att") or "").lower())
        cur = CURRENCY_WORDS.get(m.group("cur") or "") or ""
        tail = text[end:end + 16]
        if not cur:
            hit = _CUR_AFTER.match(tail) or _CUR_BEFORE.search(text[max(0, start - 8):start])
            cur = CURRENCY_WORDS.get(hit.group(1).lower().rstrip(".")) if hit else ""
        is_year = (not pct and not scale and not cur and "," not in raw and "." not in raw
                   and 1800 <= value <= 2100)
        if not is_year and not pct and not scale and not cur:
            word_after = (re.match(r"\s*([A-Za-z]+)", tail) or [None, ""])[1].lower()
            if value < 10 and "." not in raw:
                continue
            if word_after in DURATION_WORDS and value < 100:
                continue
        qualifier = None
        if _OVER.search(before) or m.group("plus") or _OVER_AFTER.match(tail):
            qualifier = "over"
        elif _UNDER.search(before) or _UNDER_AFTER.match(tail):
            qualifier = "under"
        elif _ABOUT.search(before):
            qualifier = "about"
        shown = text[m.start():end].strip()
        unit_word = re.match(r"\s?([A-Za-z]{1,4})\b", tail)
        if not (pct or scale or cur or is_year) and unit_word and unit_word.group(1).lower() in SHOWN_UNITS:
            shown += " " + unit_word.group(1)  # "10 km", "335 cars" reads better than "10"
        if cur and not m.group("cur"):
            shown += " " + (_CUR_AFTER.match(tail).group(1) if _CUR_AFTER.match(tail) else "")
        out.append({"raw": shown.strip(), "value": value * (scale or 1), "currency": cur,
                    "kind": "year" if is_year else "percent" if pct else "value", "qualifier": qualifier})
    return out


def _supported(claim: dict, evidence: list[dict]) -> tuple[bool, list[dict]]:
    """(supported, evidence numbers with the right value but another currency)."""
    wrong_currency = []
    for e in evidence:
        if e["kind"] != claim["kind"]:
            continue
        a, b = claim["value"], e["value"]
        if claim["kind"] == "year":
            close = a == b
        elif claim["qualifier"] == "over":
            close = b >= a and b <= a * 1.5 + 1
        elif claim["qualifier"] == "under":
            close = b <= a and b >= a * 0.5
        else:
            tol = 0.15 if claim["qualifier"] == "about" else 0.05
            close = abs(a - b) <= max(tol * abs(b), 1.0 if claim["kind"] == "percent" else 0.5)
        if not close:
            continue
        if claim["currency"] and e["currency"] and claim["currency"] != e["currency"]:
            wrong_currency.append(e)
            continue
        return True, []
    return False, wrong_currency


def check_claims(labelled: list[tuple[str, str]], evidence: list[str],
                 allowed_years: set[int] | None = None) -> dict:
    """Compare every claim in ``labelled`` [(where, text)] with the numbers in ``evidence``.

    Returns {"unsupported": [(where, raw)], "currency": [(where, raw, [evidence raw])]}.
    """
    pool = [c for text in evidence for c in claims(_words_to_digits(strip_citations(text)))]
    allowed_years = allowed_years or set()
    unsupported, currency, seen = [], [], set()
    for where, text in labelled:
        for c in claims(text):
            key = (c["raw"].lower(), c["kind"])
            if key in seen:
                continue
            if c["kind"] == "year" and int(c["value"]) in allowed_years:
                continue
            ok, other = _supported(c, pool)
            if ok:
                continue
            seen.add(key)
            if other:
                currency.append((where, c["raw"], list(dict.fromkeys(e["raw"] for e in other))[:3]))
            else:
                unsupported.append((where, c["raw"]))
    return {"unsupported": unsupported, "currency": currency}


# "Lekin jab humne AI models ko ... test kiya" (run 20): the channel did not run the study.
_RESEARCH_VERBS = (r"test|check|research|study|studied|analy[sz]|compare|measure|survey|experiment|benchmark|"
                   r"jaanch|jaancha|pata\s+lagaya|try|tried|review")
FIRST_PERSON_PATTERNS = [
    re.compile(rf"\b(?:humne|hamne|humney|hum\s+logon\s+ne)\b[^.?!]{{0,60}}?\b(?:{_RESEARCH_VERBS})", re.I),
    re.compile(rf"\bmaine\b[^.?!]{{0,60}}?\b(?:{_RESEARCH_VERBS})", re.I),
    re.compile(r"\b(?:we|i)\s+(?:have\s+|just\s+)?(?:tested|tried|measured|analy[sz]ed|surveyed|compared|"
               r"benchmarked|studied|reviewed|ran\s+(?:a|the|our)\s+(?:test|study|experiment))\b", re.I),
    re.compile(r"\bour\s+(?:own\s+)?(?:test|tests|testing|research|study|analysis|benchmark|experiment|survey)\b", re.I),
]


def first_person_claims(texts: list[str]) -> list[str]:
    """Phrases where the script says the channel itself did a test or study."""
    out = []
    for text in texts:
        for pattern in FIRST_PERSON_PATTERNS:
            m = pattern.search(text or "")
            if m:
                out.append(m.group(0).strip()[:70])
                break
    return out


# ---------------------------------------------------------------- names and versions

# A product word followed by a separate number is a version claim: "Gemini 3", "iPhone 16".
PRODUCT_WORDS = set("""
gpt gemini gemma claude llama qwen deepseek mistral phi grok copilot sora veo midjourney
iphone ipad pixel galaxy oneplus redmi windows android ios macos python ubuntu chrome xbox
playstation ps rtx gtx ryzen snapdragon dimensity exynos tensor kirin
""".split())
# Household names. Without a version number they are low risk, so they are not flagged.
WELL_KNOWN = set("""
chatgpt youtube youtuber whatsapp iphone ipad imac ipod macbook macos ios ipados watchos airpods
airdrop icloud facetime playstation powerpoint linkedin tiktok paypal github gitlab openai
deepmind javascript typescript wifi wi-fi ebay bluetooth instagram facebook netflix spotify
microsoft nvidia geforce radeon google gmail android
""".split())
# Letter+digit tokens that are ordinary words or measurements, not names.
COMMON_ALNUM = {"2d", "3d", "4k", "8k", "3g", "4g", "5g", "6g", "1080p", "720p", "4k60",
                "mp3", "mp4", "h264", "x86", "a4", "covid-19", "24x7"}
_UNIT_TOKEN = re.compile(
    r"^\d+(?:[.,]\d+)*(?:x|×|ms|s|sec|secs|min|mins|h|hr|hrs|gb|mb|tb|kb|k|m|b|bn|cr|fps|p|hz|khz|mhz|"
    r"ghz|w|kw|mw|mah|nm|mm|cm|km|kg|g|th|st|nd|rd|gbps|mbps|°c|°f|%)$", re.I)
_STRIP = "\"'“”‘’()[]{}<>,;:!?…*।॥|"


def _clean_token(token: str) -> str:
    return token.strip(_STRIP).rstrip(".").strip(_STRIP)


def _is_specific(part: str) -> bool:
    low = part.lower()
    if not part or low in COMMON_ALNUM or _UNIT_TOKEN.match(part):
        return False
    has_letter = any(ch.isalpha() for ch in part)
    has_digit = any(ch.isdigit() for ch in part)
    if has_letter and has_digit:
        return True  # v4.1, GPT-6.3, M5, V3
    if re.search(r"[a-z][A-Z]", part) and low not in WELL_KNOWN:
        return True  # FlashAttention, DeepSeek
    return False


def _merge_numeric(parts: list[str]) -> list[str]:
    """'GPT', '6.3' -> 'GPT-6.3' so a version stays attached to its name."""
    out: list[str] = []
    for part in parts:
        if out and re.fullmatch(r"\d+(?:\.\d+)*", part):
            out[-1] = f"{out[-1]}-{part}"
        elif part:
            out.append(part)
    return out


def specific_names(text: str) -> list[tuple[str, list[str]]]:
    """Product names and versions in a text, as (shown name, parts that must be grounded)."""
    tokens = (text or "").split()
    found: list[tuple[str, list[str]]] = []
    skip = False
    for i, raw in enumerate(tokens):
        if skip:
            skip = False
            continue
        token = _clean_token(raw)
        if not token:
            continue
        if i + 1 < len(tokens):
            nxt = _clean_token(tokens[i + 1])
            if token.lower() in PRODUCT_WORDS and re.fullmatch(r"v?\d+(?:\.\d+)*", nxt, re.I):
                found.append((f"{token} {nxt}", [f"{token} {nxt}"]))
                skip = True
                continue
        parts = [p for p in _merge_numeric(token.split("-")) if _is_specific(p)]
        if parts:
            found.append((token, parts))
    return found


def _grounded(name: str, corpus_low: str, corpus_norm: str) -> bool:
    norm = re.sub(r"[^a-z0-9]", "", name.lower())
    if not norm:
        return True
    if len(norm) <= 3:  # short ids such as V3 or M5 must match as a whole token
        pattern = r"[\s.-]*".join(re.escape(ch) for ch in norm)
        return re.search(r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9])", corpus_low) is not None
    return norm in corpus_norm


def ungrounded_names(texts: list[str], evidence: list[str], limit: int = 8) -> list[str]:
    """Names/versions used in ``texts`` that never appear in ``evidence``.

    Catches a model "correcting" a new name into one it remembers (DeepSeek-v4.1 ->
    DeepSeek-V3) and names it added from memory. It cannot tell whether a name that
    *is* in the research is used correctly.
    """
    corpus_low = " ".join(evidence).lower()
    corpus_norm = re.sub(r"[^a-z0-9]", "", corpus_low)
    out: list[str] = []
    for text in texts:
        for shown, parts in specific_names(text):
            if shown in out:
                continue
            if not all(_grounded(part, corpus_low, corpus_norm) for part in parts):
                out.append(shown)
                if len(out) >= limit:
                    return out
    return out


def match_score(a: str, b: str) -> float:
    """How strongly two texts talk about the same thing (0-1), for fact-to-scene matching."""
    sa = set(_unique_stems(terms(a, generic=False)))
    sb = set(_unique_stems(terms(b, generic=False)))
    shared = len(sa & sb)
    jaccard = shared / len(sa | sb) if sa and sb else 0.0
    na = {n["value"].replace(",", "") for n in numbers(a, include_years=True)}
    nb = {n["value"].replace(",", "") for n in numbers(b, include_years=True)}
    bonus = 0.25 * len(na & nb)
    return round(min(1.0, jaccard + 0.05 * shared + bonus), 3)

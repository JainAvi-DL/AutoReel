"""Points formulas for each pipeline step.

All formulas return ``(points_0_to_100, breakdown, why)`` so the decision log can show
exactly where every point came from. Weights are module constants on purpose: change
one here and every log line and the scorecard change with it.
"""
from __future__ import annotations

import re

from . import decisions, factcheck

# ---------------------------------------------------------------- topics

TOPIC_WEIGHTS = {"trend_strength": 0.45, "niche_fit": 0.35, "novelty": 0.20}


def novelty(topic: str, recent_topics: list[str]) -> tuple[float, str]:
    """100 = nothing like it recently; 0 = we just made this. Uses the fact-matching score."""
    best, closest = 0.0, ""
    for old in recent_topics:
        sim = factcheck.match_score(topic, old)
        if sim > best:
            best, closest = sim, old
    value = 100 * (1 - min(1.0, best / 0.6))  # a match score of 0.6+ counts as the same topic
    return round(value, 1), closest


def topic_points(topic: dict, recent_topics: list[str]) -> tuple[float, list[dict], str]:
    nov, closest = novelty(topic.get("topic", ""), recent_topics)
    total, breakdown = decisions.parts(
        trend_strength=(topic.get("trend_strength", 0), TOPIC_WEIGHTS["trend_strength"]),
        niche_fit=(topic.get("niche_fit", 0), TOPIC_WEIGHTS["niche_fit"]),
        novelty=(nov, TOPIC_WEIGHTS["novelty"]))
    why = topic.get("why_now", "")
    if closest and nov < 60:
        why = f"close to recent reel '{closest[:50]}'. " + why
    # Framing: an opinion written as a fact ("Open-weight AI is a Human Right", run 17) can't be
    # backed by research, so the topic loses points before any script is written.
    opinion = factcheck.opinions_as_fact([topic.get("topic", ""), topic.get("angle", "")])
    if opinion:
        total = max(0.0, total - OPINION_PENALTY)
        breakdown = breakdown + [{"criterion": "opinion stated as fact", "value": -OPINION_PENALTY,
                                  "weight": 1.0, "points": -float(OPINION_PENALTY)}]
        why = f"framed as an opinion ('{opinion[0][:50]}'): ask it as a question instead. " + why
    return round(total, 1), breakdown, why.strip()


OPINION_PENALTY = 15


# ---------------------------------------------------------------- research

def research_points(research: dict | None) -> tuple[float, list[dict], str]:
    research = research or {}
    facts = research.get("facts", [])
    sources = research.get("sources", [])
    if not facts:
        return 0.0, [], "no relevant facts: the script relies on the model's memory"
    numeric = sum(1 for f in facts if factcheck.best_number(f.get("text", "")))
    best_rel = max((s.get("relevance", 0.5) for s in sources), default=0.5)
    total, breakdown = decisions.parts(
        facts=(100 * min(len(facts), 6) / 6, 0.40),
        best_page_relevance=(100 * best_rel, 0.35),
        facts_with_numbers=(100 * min(numeric, 2) / 2, 0.25))
    return total, breakdown, f"{len(facts)} facts from {len(sources)} source(s), {numeric} with a number"


SUPPORTED_MATCH = 0.25   # a scene whose best research fact matches at least this much is backed by it
COVERAGE_WEIGHT = 0.40   # share of the final research score that comes from scene coverage


def research_coverage(base: dict | None, matches: list[float]) -> tuple[float, list[dict], str]:
    """Research points once the script is known: what was found (60%) and how many scenes it backs (40%).

    Run 16 scored research 83.9 for five Volkswagen facts, but only 2 of 5 scenes were about
    Volkswagen; the three TV scenes had nothing behind them. With coverage it scores 66.3.
    """
    base = base or {}
    found = float(base.get("points") or 0)
    if not matches:
        return found, base.get("breakdown") or [], base.get("why", "")
    backed = sum(1 for m in matches if (m or 0) >= SUPPORTED_MATCH)
    coverage = 100 * backed / len(matches)
    total, breakdown = decisions.parts(research_found=(found, 1 - COVERAGE_WEIGHT),
                                       scenes_backed=(coverage, COVERAGE_WEIGHT))
    why = (f"{base.get('why') or 'research'}; {backed} of {len(matches)} scenes backed by it "
           f"(fact match ≥ {SUPPORTED_MATCH})")
    return total, breakdown, why


# ---------------------------------------------------------------- scripts

DRAFT_WEIGHTS = {"critic": 0.75, "checks": 0.25}
MIN_HINDI_SHARE = 0.08    # Hinglish scripts score 0.2-0.4; English ones about 0.0-0.02
ENGLISH_FAIL = "written in English"
MIN_BACKED_SHARE = 0.6    # at least 60% of scenes must be backed by a research fact
NUMBER_FAIL = "numbers not in the research notes"
CURRENCY_FAIL = "wrong currency"
FIRST_PERSON_FAIL = "says the channel did the research"
# Failed checks that make a draft unusable however well the critic scores it.
BLOCKING_CHECKS = (ENGLISH_FAIL, "Devanagari", NUMBER_FAIL, CURRENCY_FAIL, FIRST_PERSON_FAIL)


def script_texts(script: dict) -> list[tuple[str, str]]:
    """Every line the viewer hears or reads, with where it is ("hook", "scene 2", ...)."""
    out = [("hook", script.get("hook", "")), ("hook text", script.get("hook_on_screen", ""))]
    for i, s in enumerate(script.get("scenes") or [], 1):
        out += [(f"scene {i}", s.get("narration", "")), (f"scene {i} text", s.get("on_screen_text", ""))]
    out += [("CTA", script.get("cta", "")), ("CTA text", script.get("cta_on_screen", "")),
            ("loop line", script.get("loop_line", ""))]
    return [(where, text) for where, text in out if text]


def research_evidence(topic: dict | None) -> list[str]:
    """What a number may come from: the facts, their page titles and the raw trend title
    (the LLM-written topic title is not evidence)."""
    research = (topic or {}).get("research") or {}
    return ([f.get("text", "") for f in research.get("facts", [])]
            + [s.get("title", "") for s in research.get("sources", [])]
            + [(topic or {}).get("source_trend", "")])


def claim_problems(labelled: list[tuple[str, str]], topic: dict | None, check_numbers: bool = True) -> list[str]:
    """Failed fact checks for any text: numbers/years not in the notes, wrong currency,
    and the channel claiming it ran a test. Each message starts with its *_FAIL name."""
    import datetime as dt

    problems = []
    research = (topic or {}).get("research") or {}
    if check_numbers and research.get("facts"):
        found = factcheck.check_claims(labelled, research_evidence(topic), {dt.date.today().year})
        if found["currency"]:
            where, raw, notes = found["currency"][0]
            problems.append(f"{CURRENCY_FAIL}: '{raw}' ({where}) but the notes say "
                            f"{', '.join(repr(n) for n in notes)}; keep the notes' currency and amount")
        if found["unsupported"]:
            shown = ", ".join(f"'{raw}' ({where})" for where, raw in found["unsupported"][:4])
            problems.append(f"{NUMBER_FAIL}: {shown}; use only years, amounts and versions the notes state, "
                            "written the same way (if a note says 'ten years since', say '10 saal pehle', "
                            "not a year)")
    firsts = factcheck.first_person_claims([text for _, text in labelled])
    if firsts:
        problems.append(f"{FIRST_PERSON_FAIL}: '{firsts[0]}'; the channel did not run this test. Say who did "
                        "(for example 'researchers ne test kiya' or name the lab)")
    return problems
FINAL_WEIGHTS = {"draft": 0.70, "research": 0.15, "topic": 0.15}


def script_checks(script: dict, cfg: dict, topic: dict | None = None) -> tuple[float, list[str]]:
    """Deterministic checks the critic can miss. Returns (0-100, list of failed checks)."""
    from .stages.script import word_count  # local import: stages import this module

    failed = []
    target_words = cfg.get("script", {}).get("target_seconds", 50) * 2.6
    wc = word_count(script) if script.get("scenes") is not None else 0
    penalty = 0
    if len(script.get("hook", "").split()) > 14:
        failed.append("hook longer than 14 words")
        penalty += 10
    if target_words and abs(wc - target_words) > 0.25 * target_words:
        failed.append(f"{wc} words vs ~{int(target_words)} target")
        penalty += 15
    scfg = cfg.get("script", {})
    n = len(script.get("scenes", []))
    lo, hi = int(scfg.get("min_scenes", 4)), int(scfg.get("max_scenes", 8))
    if not lo <= n <= hi:
        failed.append(f"{n} scenes (wanted {lo}-{hi})")
        penalty += 15
    thin = [i + 1 for i, s in enumerate(script.get("scenes", [])) if len(s.get("narration", "").split()) < 6]
    if thin:
        failed.append(f"scene(s) {thin} have under 6 words")
        penalty += 5 * len(thin)
    texts = [script.get("hook", ""), script.get("cta", "")] + [s.get("narration", "") for s in script.get("scenes", [])]
    if any("\u0900" <= ch <= "\u097f" for t in texts for ch in t):
        failed.append("Devanagari text (fonts show boxes)")
        penalty += 40
    language = str(cfg.get("channel", {}).get("language", "")).strip().lower()
    if language in ("hindi", "hinglish") and wc >= 30 and factcheck.hindi_share(texts) < MIN_HINDI_SHARE:
        failed.append(f"{ENGLISH_FAIL}; the channel language is {language.title()}: write Hinglish in Roman "
                      "letters (for example 'AI ab sirf chat nahi karega')")
        penalty += 35
    on_screen = [script.get("hook_on_screen", ""), script.get("cta_on_screen", "")] + [
        s.get("on_screen_text", "") for s in script.get("scenes", [])]
    opinions = factcheck.opinions_as_fact(texts + on_screen + [(topic or {}).get("topic", "")])
    if opinions:
        failed.append(f"opinion stated as fact: '{opinions[0][:60]}'; ask it as a question or say who argues it")
        penalty += 15
    research = (topic or {}).get("research") or {}
    if research.get("facts") and script.get("scenes"):
        from . import visuals  # local import: visuals imports this module's neighbours

        facts = [{**f, "text": factcheck.strip_citations(f.get("text", ""))} for f in research["facts"] if f.get("text")]
        matches = [m for _, m in visuals.assign_facts(script["scenes"], facts)]
        backed = sum(1 for m in matches if m >= SUPPORTED_MATCH)
        if backed < MIN_BACKED_SHARE * len(matches):
            weak = [i + 1 for i, m in enumerate(matches) if m < SUPPORTED_MATCH]
            failed.append(f"only {backed} of {len(matches)} scenes are backed by the research notes (scenes "
                          f"{weak}): base them on the notes, or say clearly that it is an opinion")
            penalty += min(20, 5 * len(weak))
    if research.get("facts"):
        names = factcheck.ungrounded_names(texts + [script.get("hook_on_screen", "")], research_evidence(topic))
        if names:
            failed.append("names not in research: " + ", ".join(names[:4]))
            penalty += min(30, 10 * len(names))
    for problem in claim_problems(script_texts(script), topic):
        failed.append(problem)
        penalty += 20 if problem.startswith(FIRST_PERSON_FAIL) else 15
    return float(max(0, 100 - penalty)), failed


def draft_points(review: dict, checks_value: float) -> tuple[float, list[dict]]:
    return decisions.parts(critic=(review.get("overall", 0), DRAFT_WEIGHTS["critic"]),
                           script_checks=(checks_value, DRAFT_WEIGHTS["checks"]))


def final_points(draft: float, research: float, topic: float) -> tuple[float, list[dict]]:
    return decisions.parts(draft=(draft, FINAL_WEIGHTS["draft"]),
                           research=(research, FINAL_WEIGHTS["research"]),
                           topic=(topic, FINAL_WEIGHTS["topic"]))


# ---------------------------------------------------------------- visuals and pacing

def visual_points(plan_summary: list[dict]) -> tuple[float, list[dict], str]:
    """Average planner score, reduced when many scenes fell back to the generic concept diagram."""
    entries = [e for e in plan_summary if e]
    if not entries:
        return 0.0, [], "no planned visuals"
    avg = sum(min(100.0, float(e.get("score") or 0)) for e in entries) / len(entries)
    generic = sum(1 for e in entries if e.get("kind") == "concept")
    variety = len({e.get("kind") for e in entries}) / len(entries)
    total, breakdown = decisions.parts(average_visual_score=(avg, 0.55),
                                       data_visuals=(100 * (1 - generic / len(entries)), 0.30),
                                       variety=(100 * variety, 0.15))
    return total, breakdown, f"{generic} of {len(entries)} scenes use the generic concept diagram"


def pacing_points(pacing: dict) -> tuple[float, list[dict], str]:
    max_beat = float(pacing.get("max_beat_seconds") or 4) or 4
    longest = float(pacing.get("longest_beat") or 0)
    average = float(pacing.get("average_beat") or 0)
    tail = float(pacing.get("tail_seconds") or 0)
    shots = max(0.0, 100 - 25 * max(0.0, longest - max_beat - 0.5))
    rhythm = max(0.0, 100 - 30 * max(0.0, average - 3.5))
    ending = max(0.0, 100 - 40 * max(0.0, tail - 1.0))
    total, breakdown = decisions.parts(longest_shot=(shots, 0.45), average_shot=(rhythm, 0.35),
                                       ending=(ending, 0.20))
    return total, breakdown, f"longest shot {longest}s, average {average}s, tail {tail}s"


def short(text: str, n: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"

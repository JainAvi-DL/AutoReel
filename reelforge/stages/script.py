"""Stage 2 — Script writer. Produces a scene-by-scene reel script (hook -> body -> CTA)."""
from __future__ import annotations

import re

from .. import llm

HOOK_STYLES = ["question", "shocking-stat", "myth-buster", "you-wont-believe", "pov",
               "countdown", "secret-reveal", "challenge"]
# Kept in sync with reelforge.visuals.BRIEF_KINDS ("auto" lets the planner decide).
VISUAL_BRIEFS = ["auto", "number", "comparison", "timeline", "process", "terminal", "dialogue",
                 "concept"]
LOOP_MIN_WORDS, LOOP_MAX_WORDS = 3, 12
GENERIC_CTAS = {"follow for more", "follow for more!", "like and follow", "subscribe"}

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
                    "visual": {"type": "string", "enum": VISUAL_BRIEFS,
                               "description": "best on-screen visual for this scene"},
                    "visual_note": {"type": "string",
                                    "description": "<= 15 words: what the visual shows, using only "
                                                   "facts from the narration or research notes"},
                },
                "required": ["narration", "on_screen_text", "visual_keyword", "emoji",
                             "visual", "visual_note"],
                "additionalProperties": False,
            },
        },
        "cta": {"type": "string", "description": "closing line that drives follows/comments/saves"},
        "cta_on_screen": {"type": "string",
                          "description": "<= 5 words shown during the CTA, specific to this topic"},
        "loop_line": {"type": "string",
                      "description": "3-10 words that flow back into the hook, or empty"},
    },
    "required": ["hook", "hook_on_screen", "hook_style", "scenes", "cta", "cta_on_screen",
                 "loop_line"],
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


# Words a sentence cannot end on: a loop line ending with one of these is unfinished
# ("Kyuki sach toh ye hai ki" = "Because the truth is that ..."), run 16 ended this way.
OPEN_ENDINGS = set("""
ki ke ka ko kyuki kyunki kyonki aur toh to jo jab agar ya par pe se mein me ne bhi lekin magar isliye
because that and so but or if when while the a an of to is are was with for which who
""".split())


def is_open_ended(line: str) -> bool:
    """True if the line stops mid-sentence (it only makes sense when the reel replays)."""
    text = (line or "").strip()
    if not text:
        return False
    if text.endswith(("...", "…", "—", "-", ",")):
        return True
    last = re.sub(r"[^\w]", "", text.split()[-1].lower())
    return last in OPEN_ENDINGS


def normalise(s: dict, seamless_loop: bool = False) -> dict:
    """Repair fields that would make the video look broken, whatever model wrote the script.

    * a loop line of 1-2 words ("because") or a long one becomes empty;
    * an unfinished loop line ("... ye hai ki") becomes empty unless ``seamless_loop`` is on,
      so the reel never ends mid-sentence on the first watch;
    * missing visual briefs become "auto"; unknown ones too;
    * a missing or generic on-screen CTA gets a short, topic-free default.
    """
    loop = (s.get("loop_line") or "").strip()
    if loop and not LOOP_MIN_WORDS <= len(loop.split()) <= LOOP_MAX_WORDS:
        loop = ""
    if loop and not seamless_loop and is_open_ended(loop):
        loop = ""
    s["loop_line"] = loop
    seen: set[str] = set()
    unique = []
    for scene in s.get("scenes", []):
        key = " ".join(str(scene.get("narration", "")).lower().split())
        if key and key in seen:
            continue  # small local models sometimes repeat a scene word for word
        seen.add(key)
        unique.append(scene)
    s["scenes"] = unique
    for scene in s.get("scenes", []):
        if scene.get("visual") not in VISUAL_BRIEFS:
            scene["visual"] = "auto"
        scene.setdefault("visual_note", "")
    cta_screen = (s.get("cta_on_screen") or "").strip()
    if cta_screen.lower().strip(" !.") in GENERIC_CTAS:
        cta_screen = ""
    if not cta_screen or len(cta_screen.split()) > 6:
        words = cta_screen.split()[:5]
        cta_screen = " ".join(words) if words else "SAVE THIS FOR LATER"
    s["cta_on_screen"] = cta_screen
    return s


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
            "visual": "auto",
            "visual_note": "",
        })
        if len(scenes) >= 4:
            break
    return scenes


def write(ctx, topic: dict, feedback: list[str] | None = None, previous: dict | None = None,
          provider: str | None = None, failover: bool | None = None) -> tuple[dict, str]:
    cfg = ctx.cfg
    ch = cfg["channel"]
    secs = cfg["script"]["target_seconds"]
    words = int(secs * 2.6)  # ~2.6 spoken words per second for an energetic voice
    min_scenes = max(1, min(12, int(cfg["script"].get("min_scenes", 4))))
    max_scenes = max(1, min(12, int(cfg["script"].get("max_scenes", 7))))
    if min_scenes > max_scenes:
        min_scenes, max_scenes = max_scenes, min_scenes
    # Seamless loop: the last line is unfinished and completes itself with the hook when
    # Instagram replays the reel. Off by default: on the first watch it sounds cut off.
    seamless_loop = bool(cfg["script"].get("seamless_loop", False))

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
                "cta_on_screen": "SAVE THIS FOR LATER",
                "loop_line": "",
            }
        return {
            "hook": f"Nobody talks about this, but {t.lower()} will blow your mind.",
            "hook_on_screen": "WAIT FOR IT 🤯",
            "hook_style": "you-wont-believe",
            "scenes": [
                {"narration": f"Here's the thing about {t.lower()}. Most people have it completely wrong.",
                 "on_screen_text": "Most get it wrong", "visual_keyword": t.split()[0] if t else "mystery",
                 "emoji": "🤔", "visual": "concept", "visual_note": ""},
                {"narration": f"{topic.get('angle', t)}. And the reason is simpler than you think.",
                 "on_screen_text": "The real reason", "visual_keyword": "science lab", "emoji": "🔬",
                 "visual": "concept", "visual_note": ""},
                {"narration": "Scientists and engineers have been studying this for years, and the data keeps surprising them.",
                 "on_screen_text": "The data is wild", "visual_keyword": "data technology", "emoji": "📊",
                 "visual": "concept", "visual_note": ""},
                {"narration": "Once you see it, you can never unsee it. Next time it happens, you'll know exactly why.",
                 "on_screen_text": "Now you know", "visual_keyword": "city night", "emoji": "💡",
                 "visual": "concept", "visual_note": ""},
            ],
            "cta": "Follow for one mind-blowing fact every day, and send this to someone who needs to know.",
            "cta_on_screen": "SEND THIS TO A FRIEND",
            "loop_line": "",
        }

    fb = ""
    if feedback:
        fb = ("\n\nA virality critic reviewed your previous draft and asked for these fixes — apply all of them:\n- "
              + "\n- ".join(feedback))
        if previous:
            fb += f"\n\nPrevious draft hook: {previous.get('hook')}"

    research = topic.get("research") or {}
    facts = research.get("facts") or []
    quality = (research.get("quality") or {}).get("level")
    research_block = ""
    if facts:
        notes = "\n".join(f"- {f['text']} (source: {f['source']})" for f in facts[:8])
        research_block = ("\n\nRESEARCH NOTES (base factual claims on these notes; do not add unsupported "
                          f"statistics or sources):\n{notes}")
    if quality in ("low", "none") or not facts:
        research_block += ("\n\nRESEARCH IS THIN for this topic. Do not state specific numbers, dates, "
                           "percentages or benchmark results unless they appear word for word in the "
                           "notes above. Explain the mechanism and give concrete examples instead, and "
                           "use visual 'process' or 'concept' rather than 'number' or 'comparison'.")
    visual_rules = (
        "\n\nFor each scene also choose `visual`: 'number' (one sourced number), 'comparison' (two or "
        "more values with the same unit), 'timeline' (two or more dated events), 'process' (steps or "
        "a cause-and-effect chain), 'terminal' (a real command), 'dialogue' (two sides arguing), "
        "'concept' (none of these) or 'auto'. Pick number/comparison/timeline only when those values "
        "are in the research notes. `visual_note` says in <= 15 words what the visual shows. "
        "`cta_on_screen` is <= 5 words and specific to this topic (not 'follow for more'). "
        + (f"`loop_line` is empty or {LOOP_MIN_WORDS}-10 words that flow back into the hook."
           if seamless_loop else
           f"`loop_line` is empty or one COMPLETE short sentence ({LOOP_MIN_WORDS}-10 words) that calls back "
           "to the hook. The reel must never end mid-sentence: do not end on words like 'ki', 'ke', "
           "'kyuki', 'that' or 'because'."))
    if str(ch.get("language", "")).strip().lower() in ("hindi", "hinglish"):
        visual_rules += (
            "\n\nWrite Hindi in Roman (Latin) letters, Hinglish style, for example "
            "'AI ab sirf chat nahi karega, aapka kaam khud karega'. Do NOT use Devanagari script: "
            "the video fonts cannot draw it. Keep product names in English. Every line (hook, each "
            "scene, CTA) must be Hinglish with Hindi grammar words (hai, ki, mein, aur, ko, se), even "
            "when the research notes are in English; only technical terms stay English.")
    visual_rules += ("\n\nState facts from the notes as facts. State opinions as opinions: say who holds "
                     "them ('experts argue...') or ask a question. Never present a moral or legal judgement "
                     "(for example 'X is a human right') as an established fact.")
    visual_rules += ("\n\nNumbers, years, versions and currencies: use only the ones in the research notes, "
                     "exactly as written there, on screen too ('€1.84 billion' stays euro; 'iOS 27.3' stays "
                     "27.3). If a note says 'ten years since' or 'last month', say '10 saal pehle' or "
                     "'pichhle mahine'; never work out a year yourself. The channel did not run any test or "
                     "study: never write 'humne test kiya', 'maine check kiya' or 'we tested'; say who did "
                     "it ('researchers ne test kiya', or the lab's name).")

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
                f"{min_scenes}-{max_scenes} scenes.{research_block}{visual_rules}{fb}"),
        schema=SCRIPT_SCHEMA, fallback=fallback, provider=provider, failover=failover)
    return normalise(data, seamless_loop=seamless_loop), src

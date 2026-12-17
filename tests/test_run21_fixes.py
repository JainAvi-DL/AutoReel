"""Run 21 review: every draft got "revise" and the run was rejected. The trend's own pages
gave no text (arXiv footer, an empty WebGL demo), background pages were judged against a long
general article, an arXiv ID counted as a number, and the critic's verdict alone decided."""
from types import SimpleNamespace

import pytest

from reelforge import decisions, factcheck, orchestrator, research, scoring
from reelforge.stages import director


def _ctx(cfg=None):
    logs = []
    return SimpleNamespace(decisions=decisions.Decisions(log=logs.append), log=lambda m, *a, **k: logs.append(m),
                           logs=logs, workdir=None, cfg=cfg or {}, step=lambda *a, **k: None)


# ---------------------------------------------------------------- reading the trend's own page

def _read(html: str) -> str:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            return research._page_text(page)
        finally:
            browser.close()


ABSTRACT = ("The loader, or dynamic linker, builds a process's memory image before the program runs. "
            "On Unix-like systems, the loader is tightly coupled with the C library.")


def test_a_paper_page_gives_its_abstract_not_the_footer():
    html = (f"<html><head><title>[2612.23815] Decoupling</title></head><body><main>"
            f"<h1>Decoupling the Unix Dynamic Linker from the C Library</h1>"
            f"<blockquote class='abstract mathjax'><span class='descriptor'>Abstract:</span> {ABSTRACT}</blockquote>"
            f"</main><footer><p>arXivLabs is a framework that allows collaborators to develop and share new arXiv "
            f"features directly on our website.</p></footer></body></html>")
    text = _read(html)
    assert text.startswith("The loader, or dynamic linker")
    assert text.count("The loader, or dynamic linker") == 1     # the abstract block is not read twice
    assert "arXivLabs" not in text


def test_a_demo_page_gives_its_description():
    html = ("<html><head><meta name='description' content='Eight cloud families, seven lights and a flight "
            "through the heart of a cumulus.'></head><body><canvas></canvas><div>Menu</div></body></html>")
    assert _read(html) == "Eight cloud families, seven lights and a flight through the heart of a cumulus."


def test_the_trend_page_always_gives_facts():
    topic = {"topic": "The math behind real-time volumetric clouds in a browser",
             "source_trend": "Volumetric clouds in WebGL 2, rendered in real time in the browser"}
    own = {"title": topic["source_trend"], "text": "Eight cloud families, seven lights and a flight through the "
                                                   "heart of a cumulus."}
    assert research.trend_page_facts(own, topic) == [own["text"]]
    # No text at all: the trend title is the fact.
    assert research.trend_page_facts({**own, "text": ""}, topic) == [topic["source_trend"] + "."]


# ---------------------------------------------------------------- background pages, short reference

CLOUDS = {"topic": "The math behind real-time volumetric clouds in a browser",
          "source_trend": "Volumetric clouds in WebGL 2, rendered in real time in the browser",
          "why_now": "Demonstrates the bridge between high-performance computing and accessible web tech."}
DDOS = ("A distributed denial-of-service attack floods a server with traffic from many machines. Attackers target a "
        "network service so users cannot connect. Volumetric attacks send huge packet floods to the target. ") * 8
VOLUME = ("Volume rendering is a technique to display a 2D projection of 3D volumetric data. Ray casting samples the "
          "volume and renders clouds, smoke and fog. The rendered image blends color along each ray. ") * 8


def test_a_short_trend_page_still_keeps_research_on_the_subject():
    prof = factcheck.topic_profile(CLOUDS)
    own = {"title": CLOUDS["source_trend"], "url": "https://demo", "trusted": True, "verdict": {"score": 1.0},
           "text": "Eight cloud families, seven lights and a flight through the heart of a cumulus."}
    pages = [own,
             {"title": "Volumetric DDoS attack", "url": "https://w/ddos", "text": DDOS, "trusted": False,
              "verdict": {"score": 0.55}},
             {"title": "Volume rendering", "url": "https://w/volume", "text": VOLUME, "trusted": False,
              "verdict": {"score": 0.5}}]
    ref, short = research.sense_reference(pages, CLOUDS)
    assert short and "high-performance" not in ref           # why_now is not the subject
    rejected = []
    out = research._facts_from_pages(pages, CLOUDS, prof, 4, rejected)
    assert [s["url"] for s in out["sources"]] == ["https://demo", "https://w/volume"]
    assert any(r["url"] == "https://w/ddos" and r["reason"].startswith("different subject") for r in rejected)
    assert out["facts"][0]["source"] == "https://demo"


def test_with_no_trend_page_a_page_named_after_the_topic_is_kept():
    topic = {"topic": "The science behind temperature-sensitive human survival", "source_trend": "",
             "why_now": "High search interest allows for an educational science segment."}
    prof = factcheck.topic_profile(topic)
    ref, short = research.sense_reference([], topic)
    assert short and "search interest" not in ref
    physics = ("Temperature is measured on the Kelvin scale with a thermometer. Absolute zero is the lowest point. "
               "Thermodynamics defines it through the energy of particles. ") * 8
    cyborg = ("A cyborg is a being with both organic and mechanical body parts. Implants and prosthetic technology "
              "enhance a human. Cybernetic machines and brain cells. ") * 8
    assert factcheck.off_subject("Temperature", physics, ref, prof, short=True) is None
    why = factcheck.off_subject("Robots with human brains", cyborg, ref, prof, short=True)
    assert why and why.startswith("different subject")


def test_a_paper_id_is_not_a_number_claim():
    assert factcheck.claims("Paper arXiv:2612.23815 ne ye dikhaya.") == []
    assert factcheck.claims("Ye paper 2612.23815 mein hai.") == []
    assert factcheck.claims("Isme 81.4% errors the.")              # a real value is still a claim


# ---------------------------------------------------------------- the publish gate

CFG = {"channel": {"language": "Hindi"}, "critic": {"min_score": 65},
       "script": {"target_seconds": 50, "min_scenes": 1, "max_scenes": 8}, "director": {"min_score": 70}}
TOPIC = {"topic": "AI radiologists", "research": {"facts": [
    {"text": "It's been ten years since Geoffrey Hinton famously told the world we should stop training radiologists."}]}}
CLEAN = {"hook": "AI aur radiologists ki kahani", "hook_on_screen": "AI", "cta": "Batao.", "cta_on_screen": "B",
         "scenes": [{"narration": "Hinton ne 10 saal pehle kaha tha ki training band karo.", "on_screen_text": "Hinton"}]}


def _story(points, verdict, fixes=()):
    return {"scores": {k: points for k in director.STORY_WEIGHTS}, "overall": points, "verdict": verdict,
            "big_picture": "x", "notes": ["a note"], "fixes": list(fixes)}


def _best(script=CLEAN, overall=78, verdict="revise"):
    failed = scoring.script_checks(script, CFG, TOPIC)[1]
    return {"topic": TOPIC, "script": script, "review": {"overall": overall, "verdict": verdict, "fixes": []},
            "checks_failed": failed, "provider": "gemini"}


@pytest.fixture
def no_db(monkeypatch):
    monkeypatch.setattr(orchestrator.db, "q", lambda *a, **k: [])


def test_the_director_can_pass_a_script_the_critic_left_at_revise(monkeypatch, no_db):
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (_story(82, "approve"), "gemini"))
    ctx = _ctx(CFG)
    best, passed = orchestrator.publish_gate(ctx, _best(), {}, None)
    assert passed and best["director"] == {"verdict": "approve", "points": 82}
    gate = [r for r in ctx.decisions.records if r.get("subject") == "publish gate"]
    assert gate and gate[0]["chosen"] == ["make the reel"]


def test_a_weak_director_score_still_rejects(monkeypatch, no_db):
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (_story(64, "approve"), "gemini"))
    assert not orchestrator.publish_gate(_ctx(CFG), _best(), {}, None)[1]
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (_story(60, "revise"), "gemini"))
    assert not orchestrator.publish_gate(_ctx(CFG), _best(), {}, None)[1]


def test_a_wrong_year_is_rewritten_or_the_run_is_rejected(monkeypatch, no_db):
    wrong = {**CLEAN, "hook": "2014 mein kaha gaya tha ki AI radiologists ko replace karega."}
    blocked = _best(wrong)
    assert any(f.startswith(scoring.NUMBER_FAIL) for f in blocked["checks_failed"])
    monkeypatch.setattr(orchestrator.critic, "review", lambda *a, **k: (
        {"overall": 78, "verdict": "revise", "fixes": [], "scores": {}}, "gemini"))
    # The director likes the story, but the year is not in the notes: one rewrite, still wrong.
    monkeypatch.setattr(director, "_ask", lambda *a, **k: (_story(85, "approve"), "gemini"))
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (wrong, "gemini"))
    best, passed = orchestrator.publish_gate(_ctx(CFG), blocked, {}, None)
    assert not passed and best["script"] is wrong
    # A clean rewrite replaces it and the director's approval makes the reel.
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (CLEAN, "gemini"))
    best, passed = orchestrator.publish_gate(_ctx(CFG), blocked, {}, None)
    assert passed and best["script"] is CLEAN and best["director_rewrite"]


def test_without_a_director_the_critic_still_decides(monkeypatch, no_db):
    cfg = {**CFG, "director": {"enabled": False}}
    best = _best()
    out, passed = orchestrator.publish_gate(_ctx(cfg), best, {}, None)
    assert out is best and not passed
    # Offline director (no AI provider): no approval to lean on.
    out, passed = orchestrator.publish_gate(_ctx(CFG), best, {}, None)
    assert not passed and "director" not in out

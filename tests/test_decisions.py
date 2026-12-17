"""Phase 1: points and decision records at every step."""
import json

from reelforge import config, db, decisions, orchestrator, scoring


def test_record_marks_winner_margin_and_rejections():
    logs = []
    log = decisions.Decisions(log=lambda m, *a: logs.append(m))
    pts, br = decisions.parts(critic=(80, 0.75), script_checks=(100, 0.25))
    assert pts == 85.0 and br[0]["points"] == 60.0
    rec = log.record("critic", "contest", [
        decisions.option("gemini", pts, br),
        decisions.option("ollama", 70, why="critic 70 revise"),
        decisions.option("claude", 0, why="unavailable", rejected=True)])
    assert rec["chosen"] == ["gemini"] and rec["margin"] == 15.0
    assert [o["status"] for o in rec["options"]] == ["chosen", "not chosen", "rejected"]
    assert "gemini 85.0 beats ollama 70.0 (+15.0)" in logs[0]
    assert "85.0 = critic 80×0.75 + script checks 100×0.25" in logs[1]


def test_scorecard_overall_uses_weights_and_names_weakest_part(tmp_path):
    log = decisions.Decisions(tmp_path / "decisions.json")
    for part, pts in (("topic", 70), ("research", 40), ("script", 80), ("visuals", 50), ("pacing", 90)):
        log.score(part, pts)
    card = log.overall()
    w = decisions.DEFAULT_WEIGHTS  # sound and director are not scored here, so their weight is left out
    got = {"topic": 70, "research": 40, "script": 80, "visuals": 50, "pacing": 90}
    total = sum(w[k] for k in got)
    expected = sum(got[k] * w[k] for k in got) / total
    assert card["overall"] == round(expected, 1) and card["weakest"] == "research"
    saved = json.loads((tmp_path / "decisions.json").read_text(encoding="utf-8"))
    assert saved["scorecard"]["overall"] == card["overall"]
    lines = decisions.scorecard_lines(card)
    assert lines[0].startswith(f"[points] reel scorecard: {card['overall']}/100 = topic 70×{w['topic'] / total:.0%}")
    # A second Decisions for the same folder (approval/upload) keeps what was saved.
    assert decisions.Decisions(tmp_path / "decisions.json").scorecard["overall"] == card["overall"]


def test_topic_points_penalise_repeating_a_recent_reel():
    topic = {"topic": "How GPS uses Einstein's relativity", "trend_strength": 60, "niche_fit": 80}
    fresh, _, _ = scoring.topic_points(topic, ["Why phone batteries die in winter"])
    repeat, _, why = scoring.topic_points(topic, ["How GPS uses Einstein relativity every day"])
    assert fresh > repeat and "close to recent reel" in why


def test_script_checks_catch_what_the_critic_misses():
    cfg = {"script": {"target_seconds": 20, "min_scenes": 2, "max_scenes": 4}}
    good = {"hook": "Your GPS needs Einstein.", "cta": "Follow for more.", "hook_on_screen": "GPS",
            "scenes": [{"narration": "Satellite clocks run fast because gravity is weaker up there."},
                       {"narration": "Without correction your location drifts by kilometres every day."}]}
    value, failed = scoring.script_checks(good, cfg)
    assert failed == [f"{scoring_wc(good)} words vs ~52 target"] and value == 85  # too short: -15
    bad = {**good, "scenes": [{"narration": "Short."}]}
    value_bad, failed_bad = scoring.script_checks(bad, cfg)
    assert value_bad == 100 - 15 - 15 - 5  # length, scene count, one thin scene
    assert any("1 scenes" in f for f in failed_bad) and any("under 6 words" in f for f in failed_bad)


def scoring_wc(s):
    from reelforge.stages.script import word_count
    return word_count(s)


def test_final_pick_prefers_an_approved_draft_over_more_points():
    logs = []
    ctx = type("C", (), {"log": lambda self, m, *a: logs.append(m)})()
    good_topic = {"topic": "GPS", "points": 60, "research": {"points": {"points": 80}}}
    cands = [
        {"topic": good_topic, "revision": 2, "provider": "ollama", "points": 90, "approved": False,
         "review": {"overall": 77, "verdict": "revise"}, "topic_index": 0},
        {"topic": good_topic, "revision": 0, "provider": "gemini", "points": 78, "approved": True,
         "review": {"overall": 77, "verdict": "approve"}, "topic_index": 1},
    ]
    best = orchestrator.pick_final(ctx, cands)
    assert best["provider"] == "gemini"
    assert any("not approved while another draft is" in line for line in logs)


def test_full_run_writes_decisions_and_reel_score(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "OUTPUT", tmp_path)
    db.init()
    cfg = {"channel": {"niche": "science", "audience": "adults", "tone": "clear", "language": "English"},
           "script": {"target_seconds": 20, "max_revisions": 0, "min_scenes": 2, "max_scenes": 4},
           "critic": {"min_score": 60}, "research": {"enabled": False}, "upload": {"auto_publish": False},
           "scheduler": {"keep_awake": False}, "llm": {}, "video": {}, "visuals": {}}
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(orchestrator, "_contest_providers", lambda *a, **k: [])
    monkeypatch.setattr(orchestrator, "_role_provider", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator, "_contest_judge", lambda *a, **k: None)
    monkeypatch.setattr(orchestrator.llm, "_provider", lambda: "gemini")

    topic = {"topic": "How GPS uses relativity", "angle": "", "category": "science",
             "trend_strength": 70, "niche_fit": 90, "why_now": "evergreen", "source_trend": "GPS"}

    def fake_trends(ctx):
        pts, br, _ = scoring.topic_points(topic, [])
        topic.update(points=pts, points_breakdown=br)
        decisions.decide(ctx, "trends", "topics", [decisions.option(topic["topic"], pts, br)],
                         chosen=topic["topic"])
        return {"topics": [topic]}

    sc = {"hook": "Your GPS needs Einstein.", "hook_on_screen": "GPS + EINSTEIN", "hook_style": "question",
          "cta": "Save this.", "cta_on_screen": "SAVE THIS", "loop_line": "",
          "scenes": [{"narration": "Satellite clocks run fast because gravity is weaker up there.",
                      "on_screen_text": "Clocks run fast", "visual_keyword": "gps", "emoji": ""},
                     {"narration": "Without that correction your location drifts by kilometres a day.",
                      "on_screen_text": "Drift", "visual_keyword": "map", "emoji": ""}]}
    review = {"overall": 82, "verdict": "approve", "predicted_views": "1k", "fixes": [],
              "strengths": [], "scores": {}, "reasoning": "Clear mechanism, concrete consequence."}

    def fake_render(ctx, topic, script, title):
        decisions.score(ctx, "visuals", 55, [], "test")
        decisions.score(ctx, "pacing", 90, [], "test")
        return {"duration": 20.0, "video_path": str(tmp_path / "reel.mp4"),
                "thumb_path": str(tmp_path / "t.jpg"), "plan": {"visual_plan": [{"kind": "bar_chart"}]},
                "pacing": {"max_beat_seconds": 4, "longest_beat": 3.5}}

    monkeypatch.setattr(orchestrator.trends, "run", fake_trends)
    monkeypatch.setattr(orchestrator.script, "write", lambda *a, **k: (sc, "gemini"))
    monkeypatch.setattr(orchestrator.critic, "review", lambda *a, **k: (review, "gemini"))
    monkeypatch.setattr(orchestrator.video, "render", fake_render)
    monkeypatch.setattr(orchestrator.metadata, "run", lambda *a, **k: {
        "title": "GPS", "caption": "c", "hashtags": ["#gps"], "full_caption": "c #gps"})

    run_id = db.insert("runs", started=db.now(), status="running", trigger="test", current_stage="trends")
    for s in orchestrator.STAGES:
        db.insert("stages", run_id=run_id, stage=s, status="pending")
    orchestrator._run_lock.acquire()  # start_run() normally takes it; the pipeline releases it
    orchestrator._run_pipeline(run_id)

    saved = json.loads((tmp_path / f"run_{run_id:04d}" / "decisions.json").read_text(encoding="utf-8"))
    subjects = [r["subject"] for r in saved["records"]]
    assert "topics" in subjects and "final script" in subjects
    card = saved["scorecard"]
    assert set(card["parts"]) == {"topic", "script", "visuals", "pacing"}  # research disabled in this run
    reel = db.q1("SELECT score, scorecard, status FROM reels WHERE run_id=?", (run_id,))
    assert reel["status"] == "awaiting_approval" and reel["score"] == card["overall"]
    logs = [r["msg"] for r in db.q("SELECT msg FROM logs WHERE run_id=?", (run_id,))]
    assert any(m.startswith("[points] draft 1 (gemini): ") for m in logs)
    assert any("critic's reason: Clear mechanism" in m for m in logs)
    assert any(m.startswith("[points] reel scorecard:") for m in logs)

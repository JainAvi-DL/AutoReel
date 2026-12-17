"""Runs the stages in order, records everything, and streams progress to the dashboard.

  trends -> script <-> critic (revision loop, best of N topics) -> video -> metadata
         -> approval gate (unless auto_publish) -> upload
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
import time
import traceback
from pathlib import Path

from . import config, db, events, factcheck, llm, net, power, qa, research, scoring
from . import decisions as decisions_mod
from .stages import critic, director, metadata, script, trends, upload, video

log = logging.getLogger("reelforge")
STAGES = ["trends", "script", "critic", "video", "metadata", "upload"]
_run_lock = threading.Lock()
_upload_lock = threading.Lock()
_STOP = threading.Event()        # set by stop_run(); the run stops at its next log/step/progress
_current: dict = {"run_id": None}


class RunStopped(BaseException):
    """The user pressed Stop. A BaseException, so the stages' own ``except Exception`` fallbacks
    (Pillow instead of the browser, offline scripts...) do not swallow it."""


def stop_run(run_id: int | None = None) -> bool:
    """Ask the running pipeline to stop. Returns False if that run is not running.

    The run stops at its next checkpoint: a log line, a step, or a render progress update
    (every few seconds while rendering). A single AI call or web request still finishes first.
    """
    if not _run_lock.locked() or (run_id is not None and _current["run_id"] not in (None, run_id)):
        return False
    _STOP.set()
    if _current["run_id"] is not None:
        events.publish("run", run_id=_current["run_id"], status="stopping")
    return True


def check_stop() -> None:
    if _STOP.is_set():
        raise RunStopped()


class Ctx:
    def __init__(self, run_id: int, cfg: dict, workdir: Path):
        self.run_id, self.cfg, self.workdir = run_id, cfg, workdir
        self.stage = "init"
        # Every choice in this run, with its points: run log + decisions.json + live dashboard.
        self.decisions = decisions_mod.Decisions(
            workdir / "decisions.json", log=self.log,
            publish=lambda rec: events.publish("decision", run_id=run_id, record=rec))
        self.steps: dict[str, list[dict]] = {}
        for r in db.q("SELECT stage, steps FROM stages WHERE run_id=?", (run_id,)):
            if r["steps"]:
                self.steps[r["stage"]] = json.loads(r["steps"])

    def step(self, label: str, status: str = "running", detail: str = "", stage: str | None = None):
        """Sub-step inside a stage (shown as a row inside the stage box on the pipeline board)."""
        check_stop()
        stage = stage or self.stage
        lst = self.steps.setdefault(stage, [])
        item = next((s for s in lst if s["label"] == label), None)
        now = db.now()
        if item is None:
            item = {"label": label, "status": status, "detail": detail, "started": now, "finished": None}
            lst.append(item)
        else:
            item["status"] = status
            if detail:
                item["detail"] = detail
        if status in ("done", "failed", "skipped"):
            item["finished"] = now
        db.update("stages", {"run_id": self.run_id, "stage": stage}, steps=json.dumps(lst))
        events.publish("step", run_id=self.run_id, stage=stage, steps=lst)

    def fail_open_steps(self, stage: str):
        for s in self.steps.get(stage, []):
            if s["status"] == "running":
                self.step(s["label"], "failed", stage=stage)

    def preview(self):
        events.publish("preview", run_id=self.run_id, stage=self.stage)

    def partial(self, stage: str, patch: dict):
        """Publish part of a stage's output before the stage finishes (the Studio animates from it)."""
        row = db.q1("SELECT output FROM stages WHERE run_id=? AND stage=?", (self.run_id, stage))
        out = json.loads(row["output"]) if row and row["output"] else {}
        out.update(patch)
        db.update("stages", {"run_id": self.run_id, "stage": stage}, output=json.dumps(out, default=str))
        events.publish("partial", run_id=self.run_id, stage=stage, patch=patch)

    def log(self, msg: str, level: str = "info"):
        check_stop()
        db.insert("logs", run_id=self.run_id, ts=db.now(), level=level, stage=self.stage, msg=msg)
        events.publish("log", run_id=self.run_id, stage=self.stage, level=level, msg=msg)
        getattr(log, "warning" if level == "warn" else level if level in ("info", "error") else "info")(
            "[run %s][%s] %s", self.run_id, self.stage, msg)

    def progress(self, pct: int, note: str = ""):
        check_stop()
        events.publish("progress", run_id=self.run_id, stage=self.stage, pct=pct, note=note)

    def begin(self, stage: str):
        self.stage = stage
        db.update("stages", {"run_id": self.run_id, "stage": stage}, status="running", started=db.now())
        db.update("runs", {"id": self.run_id}, current_stage=stage)
        events.publish("stage", run_id=self.run_id, stage=stage, status="running")

    def end(self, stage: str, output: dict, status: str = "done"):
        db.update("stages", {"run_id": self.run_id, "stage": stage}, status=status,
                  finished=db.now(), output=json.dumps(output, default=str))
        events.publish("stage", run_id=self.run_id, stage=stage, status=status, output=output)


def is_running() -> bool:
    return _run_lock.locked()


def _reels_today() -> int:
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    return db.q1("SELECT COUNT(*) n FROM reels WHERE created >= ? AND status != 'rejected'", (start,))["n"]


def start_run(trigger: str = "manual") -> int | None:
    """Kick off a run in the background. Returns run id, or None if one is already going."""
    if not _run_lock.acquire(blocking=False):
        return None
    run_id = db.insert("runs", started=db.now(), status="running", trigger=trigger, current_stage="trends")
    for s in STAGES:
        db.insert("stages", run_id=run_id, stage=s, status="pending")
    events.publish("run", run_id=run_id, status="running")
    threading.Thread(target=_run, args=(run_id,), daemon=True, name=f"run-{run_id}").start()
    return run_id


def _role_provider(cfg: dict, role: str) -> str | None:
    """Return a configured role provider (script/critic) when it is available."""
    preferred = cfg.get("llm", {}).get("routing", {}).get(role, "auto")
    if preferred and preferred != "auto" and llm.available(preferred):
        return preferred
    return None


def _contest_providers(cfg: dict) -> list[str]:
    """Return the configured contest providers that are actually available."""
    ccfg = cfg.get("llm", {}).get("contest", {}) or {}
    if not ccfg.get("enabled"):
        return []
    wanted = ccfg.get("providers") or ["gemini", "ollama"]
    providers = []
    for provider in wanted:
        if provider in ("gemini", "ollama", "anthropic") and provider not in providers:
            if llm.available(provider):
                providers.append(provider)
    return providers


def _contest_judge(cfg: dict) -> str | None:
    ccfg = cfg.get("llm", {}).get("contest", {}) or {}
    preferred = ccfg.get("judge", "auto")
    if preferred != "auto" and llm.available(preferred):
        return preferred
    active = llm._provider()
    if llm.available(active):
        return None
    for provider in ccfg.get("providers") or ["gemini", "ollama"]:
        if llm.available(provider):
            return provider
    return None


def unverified_names(topic: dict, sc: dict, meta: dict | None = None) -> list[str]:
    """Product names/versions in the script or title that the research never mentions.

    Evidence is the research facts, their page titles and the raw trend title. The
    LLM-written topic title and angle are deliberately not evidence.
    """
    research = topic.get("research") or {}
    evidence = ([f.get("text", "") for f in research.get("facts", [])]
                + [s.get("title", "") for s in research.get("sources", [])]
                + [topic.get("source_trend", "")])
    texts = [sc.get("hook", ""), sc.get("hook_on_screen", ""), sc.get("cta", ""),
             sc.get("cta_on_screen", ""), sc.get("loop_line", "")]
    for scene in sc.get("scenes", []):
        texts += [scene.get("narration", ""), scene.get("on_screen_text", "")]
    if meta:
        # Credit lines ("Photo: ... CC BY 2.0 (https://flickr...)") are added by us, not claims
        # (run 24 flagged a Flickr address as an unverified name).
        credits = set(meta.get("credits") or [])
        caption = "\n".join(line for line in str(meta.get("caption", "")).splitlines()
                            if line.strip() not in credits and not line.strip().startswith("Photo: "))
        texts += [meta.get("title", ""), re.sub(r"https?://\S+", " ", caption)]
    return factcheck.ungrounded_names(texts, evidence)


WEAK_SOURCE_MATCH = scoring.SUPPORTED_MATCH  # fact match below this: the scene is not backed by research


def quality_flags(topic: dict, vid: dict, writer: str | None, cfg: dict,
                  sc: dict | None = None, meta: dict | None = None) -> list[str]:
    """Warnings for the Approval queue: things a human should check before approving."""
    flags = []
    if vid.get("voice_engine") == "sapi":
        flags.append("Voice: Edge TTS failed 3 times, so the Windows fallback voice was used (robotic, English "
                     "accent). Re-run before posting.")
    research_cfg = cfg.get("research", {})
    research = topic.get("research")
    quality = (research or {}).get("quality") or {}
    if quality.get("level") in ("low", "none"):
        flags.append(f"Low research: {quality.get('note')}. Check the facts before approving.")
    elif research_cfg.get("enabled", True) and not research:
        flags.append("No research: browser research failed, so facts are unverified.")
    if sc:
        on_screen = " ".join([sc.get("hook", ""), sc.get("hook_on_screen", ""), sc.get("cta", ""),
                              sc.get("cta_on_screen", "")]
                             + [s.get("narration", "") + " " + s.get("on_screen_text", "")
                                for s in sc.get("scenes", [])])
        if any("\u0900" <= ch <= "\u097f" for ch in on_screen):
            flags.append("Devanagari text on screen: the current video fonts draw it as boxes. "
                         "Re-run, or ask for Hinglish in Roman letters.")
    if sc and (research or {}).get("facts"):
        names = unverified_names(topic, sc, meta)
        if names:
            flags.append(f"Unverified names: {', '.join(names)}. They are not in the research notes; "
                         "the model may have used an old or invented name, so check them before approving.")
    if sc:
        for problem in scoring.claim_problems(scoring.script_texts(sc), topic):
            flags.append(f"Fact check: {problem[:220]}. Fix it before approving.")
    for problem in (meta or {}).get("problems") or []:
        flags.append(f"Caption check: {problem[:220]}. Edit the caption before approving.")
    if writer == "offline":
        flags.append("Offline template script: no AI model wrote this draft.")
    plan = (vid.get("plan") or {}).get("visual_plan") or []
    if plan:
        generic = sum(1 for entry in plan if entry.get("kind") == "concept")
        if generic * 2 >= len(plan):
            flags.append(f"Generic visuals: {generic} of {len(plan)} scenes fell back to a concept diagram.")
    if plan and (research or {}).get("facts"):
        # A scene whose best research fact shares almost nothing with it is the model talking
        # from memory. Run 16: three TV scenes were "backed" only by a Volkswagen page.
        weak = [e for e in plan if (e.get("fact_match") or 0) < WEAK_SOURCE_MATCH]
        if weak and len(weak) * 3 >= len(plan):
            scenes = (vid.get("plan") or {}).get("scenes") or []
            names = [str(scenes[e["scene"]].get("title", "")) if e.get("scene", 99) < len(scenes) else f"scene {e.get('scene')}"
                     for e in weak]
            flags.append(f"Weakly sourced: {len(weak)} of {len(plan)} scenes have little or no research behind "
                         f"them ({', '.join(n for n in names if n)[:160]}). Check those claims before approving.")
    pacing = vid.get("pacing") or {}
    max_beat = float(pacing.get("max_beat_seconds") or 0)
    if max_beat and pacing.get("longest_beat", 0) > max_beat + 1.5:
        flags.append(f"Slow pacing: one shot is held for {pacing['longest_beat']}s.")
    return flags


def _draft(ctx: Ctx, topic: dict, ti: int, total_topics: int, rev: int, provider: str | None,
          judge: str | None, insights: dict, candidates: list[dict],
          feedback: list[str] | None = None, previous: dict | None = None,
          contest: bool = False):
    """Write one draft, score it with the same judge, and record the result.

    Contest drafts never fail over to another provider, so each entry is really
    written by the model it is named after.
    """
    short = topic["topic"][:34]
    label = (f"T{ti + 1} · {provider} · {short}" if provider and rev == 0 else
             f"T{ti + 1} v{rev + 1} · {provider} · {short}" if provider else
             f"T{ti + 1}{f' v{rev + 1}' if rev else ''} · {short}")
    ctx.stage = "script"
    ctx.step(label, "running", f"writing with {provider or 'active provider'}…")
    ctx.progress(int(100 * ti / max(total_topics, 1)),
                 f"writing '{topic['topic']}' (draft {rev + 1})")
    sc, src = script.write(ctx, topic, feedback=feedback, previous=previous, provider=provider,
                           failover=False if contest else None)
    ctx.step(label, "done", f"{script.word_count(sc)} words · {src}")
    ctx.log(f"Draft {rev + 1} for '{topic['topic']}' via {src}: {sc['hook']}")
    ctx.stage = "critic"
    ctx.step(label, "running", "scoring…")
    review, csrc = critic.review(ctx, topic, sc, insights, provider=judge)
    ok = review["overall"] >= ctx.cfg["critic"]["min_score"] and review["verdict"] == "approve"
    ctx.step(label, "done" if ok else "failed" if review["verdict"] == "reject" else "skipped",
             f"{review['overall']}/100 · {review['verdict']}")
    ctx.log(f"Critic ({csrc}) scored {review['overall']}/100 → {review['verdict']}"
            f" · predicted {review['predicted_views']}")
    # Points = critic score (75%) + deterministic checks the critic can miss (25%).
    checks_value, failed = scoring.script_checks(sc, ctx.cfg, topic)
    if failed:
        # The next draft must fix what the checks found, not only what the critic noticed.
        review = {**review, "fixes": [f"Script check: {f}" for f in failed] + list(review.get("fixes") or [])}
    blocking = [f for f in failed if f.startswith(scoring.BLOCKING_CHECKS)]
    if blocking and ok:
        ok = False
        ctx.log(f"Draft {rev + 1} not approved: {blocking[0][:120]}", "warn")
    points, breakdown = scoring.draft_points(review, checks_value)
    opt = decisions_mod.option("draft", points, breakdown)
    ctx.log(f"[points] draft {rev + 1} ({provider or src}): {decisions_mod.formula(opt)}"
            + (f" | checks failed: {'; '.join(failed)}" if failed else " | all checks passed"))
    if review.get("reasoning"):
        ctx.log(f"   critic's reason: {scoring.short(review['reasoning'], 300)}")
    if src != "offline" or provider is None:
        candidates.append({"topic": topic, "script": sc, "review": review, "revision": rev,
                           "provider": provider or src, "topic_index": ti, "points": points,
                           "breakdown": breakdown, "checks_failed": failed, "approved": ok})
        ctx.partial("critic", {"drafts": _drafts(candidates)})
    return sc, src, review, csrc, ok


def _run(run_id: int):
    """Run the pipeline with idle sleep blocked (a sleeping laptop pauses the render)."""
    keep = config.load().get("scheduler", {}).get("keep_awake", True)
    with power.keep_awake(keep) as awake:
        _run_pipeline(run_id, awake)


def _run_pipeline(run_id: int, awake: bool = False):
    cfg = config.load()
    workdir = config.OUTPUT / f"run_{run_id:04d}"
    workdir.mkdir(parents=True, exist_ok=True)
    ctx = Ctx(run_id, cfg, workdir)
    if awake:
        ctx.log("Keeping the computer awake until this run finishes "
                "(closing the lid still puts it to sleep)")
    _STOP.clear()
    _current["run_id"] = run_id
    try:
        t0 = time.time()
        if net.install():
            ctx.log(f"Network: IPv6 works ({time.time() - t0:.1f}s check)")
        else:
            ctx.log("Network: IPv6 does not answer on this network, so Python connects over IPv4 only "
                    "(otherwise every AI call waits ~21 s per IPv6 address)", "warn")
    except Exception as e:  # never stop a run for the network check
        ctx.log(f"Network check skipped ({type(e).__name__})", "warn")
    try:
        # 1 ─ Trends
        ctx.begin("trends")
        tr = trends.run(ctx)
        if not tr["topics"]:
            raise RuntimeError("No usable topics found")
        if cfg.get("research", {}).get("enabled", True):
            ctx.step("Browser research", "running", "reading public sources…")
            try:
                research.enrich_topics(ctx, tr["topics"])
                source_count = sum(len(t.get("research", {}).get("sources", [])) for t in tr["topics"])
                fact_count = sum(len(t.get("research", {}).get("facts", [])) for t in tr["topics"])
                ctx.step("Browser research", "done" if source_count else "skipped",
                         f"{source_count} sources · {fact_count} facts")
            except Exception as e:
                ctx.step("Browser research", "failed", type(e).__name__)
                ctx.log(f"Browser research unavailable: {e}", "warn")
        else:
            ctx.step("Browser research", "skipped", "disabled in Settings")
        qa.review(ctx, "trends", qa.trends_checks(tr, tr["topics"]))
        ctx.end("trends", tr)
        (workdir / "research.json").write_text(
            json.dumps([{"topic": t["topic"], "research": t.get("research", {})} for t in tr["topics"]],
                       indent=2, ensure_ascii=False), encoding="utf-8")

        # 2+3 ─ Script ⇄ Critic for each candidate topic; keep the best
        insights = critic.history_insights()
        candidates = []
        script_pref = cfg.get("llm", {}).get("routing", {}).get("script", "auto")
        critic_pref = cfg.get("llm", {}).get("routing", {}).get("critic", "auto")
        script_role = _role_provider(cfg, "script")
        critic_role = _role_provider(cfg, "critic")
        if script_pref != "auto":
            ctx.log(f"Draft writer: {script_role} (configured)" if script_role else
                    f"Configured draft writer '{script_pref}' unavailable; using active provider", 
                    "info" if script_role else "warn")
        if critic_pref != "auto":
            ctx.log(f"Critic/judge: {critic_role} (configured)" if critic_role else
                    f"Configured critic '{critic_pref}' unavailable; using active judge", 
                    "info" if critic_role else "warn")
        contest_available = [] if script_role else _contest_providers(cfg)
        contest_providers = contest_available if len(contest_available) >= 2 else []
        fallback_provider = contest_available[0] if len(contest_available) == 1 else None
        judge = critic_role or _contest_judge(cfg)
        judge_label = judge or llm._provider()
        if judge_label == "none":
            judge_label = "offline"
        if script_role:
            ctx.log("Model contest skipped because a fixed draft writer is configured")
        elif contest_providers:
            ctx.log(f"Model contest enabled: {' vs '.join(contest_providers)} · judge {judge_label}")
        elif fallback_provider:
            ctx.log(f"Model contest needs two providers; using {fallback_provider} as single writer")
        else:
            ctx.log("Model contest off or fewer than two providers available; using single writer")
        ctx.begin("script")
        db.update("stages", {"run_id": run_id, "stage": "critic"}, status="running", started=db.now())
        events.publish("stage", run_id=run_id, stage="critic", status="running")
        ctx.step("Load channel history", "done",
                 "cold start" if insights.get("cold_start") else f"{insights['published_with_metrics']} reels",
                 stage="critic")
        for ti, topic in enumerate(tr["topics"]):
            fb, prev = None, None
            current_provider = fallback_provider or script_role
            start_rev = 0
            if len(contest_providers) >= 2:
                results = []
                for provider in contest_providers:
                    sc_p, src_p, review_p, csrc_p, ok_p = _draft(
                        ctx, topic, ti, len(tr["topics"]), 0, provider, judge, insights, candidates,
                        contest=True)
                    if src_p != "offline":
                        cand = candidates[-1]  # _draft just recorded it, with its points
                        results.append({"provider": provider, "script": sc_p, "review": review_p,
                                        "src": src_p, "csrc": csrc_p, "ok": ok_p,
                                        "points": cand.get("points", review_p["overall"]),
                                        "breakdown": cand.get("breakdown", []),
                                        "failed": cand.get("checks_failed", [])})
                    else:
                        ctx.log(f"Contest: {provider} returned an offline template; excluded", "warn")
                if results:
                    # Highest points wins; ties go to the provider listed first in the config.
                    best_round = max(results, key=lambda r: r["points"])
                    top = [r for r in results if r["points"] == best_round["points"]]
                    if len(results) == 1:
                        basis = f"only {best_round['provider']} returned an AI draft"
                    elif len(top) == 1:
                        runner = max((r for r in results if r is not best_round), key=lambda r: r["points"])
                        basis = (f"more points ({best_round['points']} vs {runner['points']}, "
                                 f"+{round(best_round['points'] - runner['points'], 1)})")
                    else:
                        basis = (f"tied at {best_round['points']} points; "
                                 f"chose {best_round['provider']} by configured order")
                    contest_opts = [decisions_mod.option(
                        r["provider"], r["points"], r["breakdown"],
                        why=(f"critic {r['review']['overall']} {r['review']['verdict']}"
                             + (f"; failed: {', '.join(r['failed'])}" if r["failed"] else "")))
                        for r in results]
                    contest_opts += [decisions_mod.option(p, 0, why="returned an offline template", rejected=True)
                                     for p in contest_providers if p not in {r["provider"] for r in results}]
                    decisions_mod.decide(ctx, "critic", f"model contest for '{topic['topic'][:40]}'",
                                         contest_opts, chosen=best_round["provider"],
                                         rule="most points (critic 75% + script checks 25%); "
                                              "ties go to the first provider in the config",
                                         note=f"judge: {judge_label}")
                    ctx.log(
                        f"Model contest winner for '{topic['topic']}': {best_round['provider']} "
                        f"({best_round['points']} points, critic {best_round['review']['overall']}/100). "
                        f"Basis: {basis}. Judge: {judge_label}.")
                    ctx.step(f"T{ti + 1} · Model contest", "done",
                             f"{best_round['provider']} · {best_round['review']['overall']}/100",
                             stage="critic")
                    sc, review = best_round["script"], best_round["review"]
                    current_provider = best_round["provider"]
                    fb, prev = review["fixes"], sc
                    if review["verdict"] == "reject" or best_round["ok"]:
                        continue
                    start_rev = 1
                else:
                    ctx.log("Model contest produced no usable AI drafts; using normal writer", "warn")
            for rev in range(start_rev, cfg["script"]["max_revisions"] + 1):
                sc, src, review, csrc, ok = _draft(
                    ctx, topic, ti, len(tr["topics"]), rev, current_provider, judge,
                    insights, candidates, feedback=fb, previous=prev)
                if review["verdict"] == "reject":
                    break
                if ok:
                    break
                fb, prev = review["fixes"], sc
        ctx.stage = "critic"
        best = pick_final(ctx, candidates)
        ctx.step("Pick winner", "done",
                 f"{best.get('provider', 'auto')} · {best['topic']['topic'][:30]} · "
                 f"{best.get('final_points')} pts", stage="critic")
        ctx.log(f"Final script selection: '{best['topic']['topic']}' via {best.get('provider', 'auto')} "
                f"with {best.get('final_points')} points (critic {best['review']['overall']}/100)")
        # Scorecard: the first three parts are known once the script is chosen.
        t_pts = best["topic"].get("points")
        if t_pts is not None:
            ctx.decisions.score("topic", t_pts, best["topic"].get("points_breakdown"),
                                scoring.short(best["topic"].get("why_now", ""), 140))
        r_pts = (best["topic"].get("research") or {}).get("points")
        if r_pts:
            ctx.decisions.score("research", r_pts["points"], r_pts["breakdown"], r_pts["why"])
        elif cfg.get("research", {}).get("enabled", True):
            ctx.decisions.score("research", 0, [], "no research for this topic")
        ctx.decisions.score("script", best.get("points", best["review"]["overall"]), best.get("breakdown"),
                            "; ".join(best.get("checks_failed", [])) or "all script checks passed")
        ctx.stage = "script"
        ctx.end("script", {"winner": best["script"], "topic": best["topic"],
                           "drafts": len(candidates), "winner_provider": best.get("provider")})
        ctx.stage = "critic"
        passed = (best["review"]["overall"] >= cfg["critic"]["min_score"]
                  and best["review"]["verdict"] == "approve")
        if not passed and best["review"]["overall"] >= cfg["critic"]["min_score"]:
            # Run 21: nine drafts scored 60-83 and every verdict was "revise", so the run was
            # rejected. A script that passes the score and every blocking fact check now goes
            # to the director, who may approve it or ask for one rewrite (see publish_gate).
            best, passed = publish_gate(ctx, best, insights, judge)
        ctx.end("critic", {"best": best["review"], "insights": insights, "drafts": _drafts(candidates),
                           "leaderboard": [{"topic": c["topic"]["topic"], "revision": c["revision"],
                                            "provider": c.get("provider"),
                                            "score": c["review"]["overall"],
                                            "verdict": c["review"]["verdict"]}
                                           for c in sorted(candidates,
                                                           key=lambda c: -c["review"]["overall"])]})
        if not passed:
            best_score = best["review"]["overall"]
            if best_score < cfg["critic"]["min_score"]:
                reason = (f"Best script scored {best_score} < {cfg['critic']['min_score']}; "
                          "run rejected so a weak reel never gets made")
            else:
                story = best.get("director") or {}
                blocking = [f for f in best.get("checks_failed") or [] if f.startswith(scoring.BLOCKING_CHECKS)]
                reason = (f"Best script scored {best_score}/100 but its verdict was "
                          f"'{best['review']['verdict']}' after all revisions; run rejected because "
                          + (f"a fact check still fails ({blocking[0][:120]})" if blocking else
                             f"the director did not approve it either ({story.get('verdict')}, "
                             f"{story.get('points', 0):.0f} points)" if story else
                             "the critic did not approve it and no director was available"))
            ctx.log(reason, "warn")
            for s in ("video", "metadata", "upload"):
                ctx.end(s, {}, status="skipped")
            db.update("runs", {"id": run_id}, status="rejected", finished=db.now())
            events.publish("run", run_id=run_id, status="rejected")
            return
        ctx.log(f"Winner: '{best['topic']['topic']}' ({best['review']['overall']}/100) "
                f"via {best.get('provider', 'auto')}")
        ctx.stage = "critic"
        if not best.get("director"):  # the gate may already have run the director's story review
            best = direct_story(ctx, best, insights, judge)
        qa.review(ctx, "script", qa.script_checks(best["script"], best.get("checks_failed") or [],
                                                   best["review"], cfg))
        topic, sc, review = best["topic"], best["script"], best["review"]

        # 4 ─ Video
        ctx.begin("video")
        vid = video.render(ctx, topic, sc, title=sc["hook_on_screen"])
        ctx.end("video", vid)

        # 5 ─ Metadata
        ctx.begin("metadata")
        meta = metadata.run(ctx, topic, sc, insights)
        meta = metadata.add_credits(meta, vid.get("credits") or [])
        ctx.end("metadata", meta)
        (workdir / "caption.txt").write_text(meta["full_caption"], encoding="utf-8")
        (workdir / "script.json").write_text(json.dumps({"topic": topic, "script": sc, "review": review,
                                                         "metadata": meta,
                                                         "provider": best.get("provider")},
                                                        indent=2, ensure_ascii=False),
                                             encoding="utf-8")

        qa.review(ctx, "metadata", qa.metadata_checks(meta, cfg))
        flags = quality_flags(topic, vid, best.get("provider"), cfg, sc, meta)
        flags += [f for f in qa.flags(workdir) if not f.startswith(("QA (script): facts match",
                                                                   "QA (metadata): caption facts"))]
        scfg = cfg.get("scoring", {}) or {}
        card = ctx.decisions.overall(scfg.get("weights"))
        for line in decisions_mod.scorecard_lines(card):
            ctx.log(line)
        flag_below = float(scfg.get("flag_below", decisions_mod.DEFAULT_FLAG_BELOW))
        if card.get("overall") is not None and card["overall"] < flag_below:
            weakest = card.get("weakest")
            part = card["parts"].get(weakest, {}) if weakest else {}
            flags.append(f"Low reel score: {card['overall']}/100 (below {flag_below:g}). Weakest part: "
                         f"{weakest} {part.get('points')} ({part.get('why', '')}).")
        for flag in flags:
            ctx.log(f"Review flag: {flag}", "warn")
        reel_id = db.insert(
            "reels", run_id=run_id, created=db.now(), topic=topic["topic"], category=topic.get("category"),
            hook=sc["hook"], hook_style=sc["hook_style"], script=json.dumps(sc, ensure_ascii=False),
            title=meta["title"], caption=meta["caption"], hashtags=" ".join(meta["hashtags"]),
            duration=vid["duration"], video_path=vid["video_path"], thumb_path=vid["thumb_path"],
            critic_score=review["overall"], predicted_views=review["predicted_views"],
            flags=json.dumps(flags, ensure_ascii=False), score=card.get("overall"),
            scorecard=json.dumps(card, ensure_ascii=False), status="awaiting_approval")

        # 6 ─ Upload (or wait for approval)
        if cfg["upload"].get("auto_publish"):
            _do_upload(ctx, reel_id)
        else:
            ctx.stage = "upload"
            ctx.step("Human approval", "running", "waiting in Approval queue")
            db.update("stages", {"run_id": run_id, "stage": "upload"}, status="waiting")
            events.publish("stage", run_id=run_id, stage="upload", status="waiting")
            ctx.log("Reel ready — waiting in the Approval Queue for you to publish")
            db.update("runs", {"id": run_id}, status="awaiting_approval", finished=db.now())
            events.publish("run", run_id=run_id, status="awaiting_approval")
    except RunStopped:
        _STOP.clear()
        stage = ctx.stage
        for s in ctx.steps.get(stage, []):
            if s["status"] == "running":
                s.update(status="skipped", finished=db.now())
        db.update("stages", {"run_id": run_id, "stage": stage}, status="skipped", finished=db.now(),
                  steps=json.dumps(ctx.steps.get(stage, [])))
        for s in STAGES[STAGES.index(stage) + 1 if stage in STAGES else 0:]:
            db.update("stages", {"run_id": run_id, "stage": s}, status="skipped")
        db.insert("logs", run_id=run_id, ts=db.now(), level="warn", stage=stage,
                  msg=f"Run stopped by you during '{stage}'")
        db.update("runs", {"id": run_id}, status="stopped", error="stopped by the user", finished=db.now())
        events.publish("stage", run_id=run_id, stage=stage, status="skipped")
        events.publish("run", run_id=run_id, status="stopped")
    except Exception as e:
        _STOP.clear()  # a stop pressed now must not interrupt the failure report
        ctx.log(f"{type(e).__name__}: {e}", "error")
        log.debug(traceback.format_exc())
        ctx.fail_open_steps(ctx.stage)
        db.update("stages", {"run_id": run_id, "stage": ctx.stage}, status="failed", finished=db.now())
        db.update("runs", {"id": run_id}, status="failed", error=str(e)[:500], finished=db.now())
        events.publish("stage", run_id=run_id, stage=ctx.stage, status="failed")
        events.publish("run", run_id=run_id, status="failed")
    finally:
        _STOP.clear()
        _current["run_id"] = None
        _run_lock.release()


def publish_gate(ctx, best: dict, insights: dict, judge: str | None) -> tuple[dict, bool]:
    """The critic did not approve, but the script passes the minimum score. The director decides.

    Passes when the script (or the director's rewrite) has no blocking fact check, and either
    the critic approves it or the director approves it with at least director.min_score points.
    """
    cfg = ctx.cfg
    dcfg = director.settings(cfg)
    if not dcfg["enabled"]:
        return best, False
    best = direct_story(ctx, best, insights, judge)
    story = best.get("director") or {}
    review = best["review"]
    blocking = [f for f in best.get("checks_failed") or [] if f.startswith(scoring.BLOCKING_CHECKS)]
    critic_ok = review["verdict"] == "approve" and review["overall"] >= cfg["critic"]["min_score"]
    director_ok = (story.get("verdict") == "approve" and story.get("points", 0) >= float(dcfg["min_score"])
                   and review["overall"] >= cfg["critic"]["min_score"])
    passed = not blocking and (critic_ok or director_ok)
    decisions_mod.decide(ctx, "director", "publish gate", [
        decisions_mod.option("make the reel", story.get("points", 0) if passed else 0, rejected=not passed,
                             why=("critic approves the rewrite" if critic_ok else
                                  f"director approves ({story.get('points', 0):.0f} points)") if passed else
                                 (f"blocked: {blocking[0][:100]}" if blocking else
                                  f"director says {story.get('verdict', 'n/a')} "
                                  f"({story.get('points', 0):.0f} < {dcfg['min_score']})")),
        decisions_mod.option("reject the run", 50, why=f"critic {review['overall']} {review['verdict']}")],
        chosen="make the reel" if passed else "reject the run",
        rule="the critic did not approve: the director decides; no blocking fact check may remain")
    if passed:
        ctx.log(f"Publish gate: the critic said '{review['verdict']}' ({review['overall']}), the director "
                f"approved the script ({story.get('points', 0):.0f} points)")
    return best, passed


def direct_story(ctx, best: dict, insights: dict, judge: str | None) -> dict:
    """The director's story review of the winning script, with one rewrite when it asks for one.

    The rewrite is kept only if the director scores it higher and it passes the critic and
    every blocking script check; otherwise the original stays. Returns the (possibly new) winner.
    """
    cfg = ctx.cfg
    dcfg = director.settings(cfg)
    if not dcfg["enabled"]:
        return best
    try:
        recent = [r["topic"] for r in db.q("SELECT topic FROM reels ORDER BY created DESC LIMIT 10")]
    except Exception:
        recent = []
    topic, sc = best["topic"], best["script"]
    ctx.step("Director review", "running", "big picture…")
    story, src = director.review_script(ctx, topic, sc, best["review"], best.get("checks_failed") or [], recent)
    if src == "offline":
        ctx.step("Director review", "skipped", "no AI provider")
        ctx.log("Director: no AI provider is available, so the story was not reviewed")
        return best
    director.record_story(ctx, story, src, "winning script")
    was_blocked = [f for f in best.get("checks_failed") or [] if f.startswith(scoring.BLOCKING_CHECKS)]
    # A wrong year or a "we tested" claim gets a rewrite even when the director likes the story.
    if (story["verdict"] == "revise" or story["points"] < float(dcfg["min_score"]) or was_blocked) \
            and dcfg["rewrite"] and (story.get("fixes") or was_blocked):
        ctx.step("Director review", "running", "rewrite with the director's notes")
        provider = best.get("provider") if best.get("provider") not in (None, "offline", "auto") else None
        feedback = ([f"Director: {f}" for f in story["fixes"]]
                    + [f"Script check: {f}" for f in best.get("checks_failed") or []])
        new_sc, wsrc = script.write(ctx, topic, feedback=feedback, previous=sc, provider=provider)
        if wsrc != "offline":
            new_review, _ = critic.review(ctx, topic, new_sc, insights, provider=judge)
            checks_value, failed = scoring.script_checks(new_sc, cfg, topic)
            new_story, _ = director.review_script(ctx, topic, new_sc, new_review, failed, recent)
            blocking = [f for f in failed if f.startswith(scoring.BLOCKING_CHECKS)]
            ok = (new_review["verdict"] != "reject" and new_review["overall"] >= cfg["critic"]["min_score"]
                  and not blocking)
            # Correct facts outrank polish: a clean rewrite replaces an original with a wrong year or a
            # false claim even if the critic wants more polish. A clean original is only replaced by an
            # approved rewrite that the director scores higher.
            better = ok and (bool(was_blocked) or (new_review["verdict"] == "approve"
                                                   and new_story["points"] > story["points"]))
            decisions_mod.decide(ctx, "director", "director's rewrite", [
                decisions_mod.option("rewrite", new_story["points"], rejected=not ok,
                                     why=(f"critic {new_review['overall']} {new_review['verdict']}"
                                          + (f"; blocked: {blocking[0][:90]}" if blocking else
                                             "; passes every fact check"))),
                decisions_mod.option("original", story["points"],
                                     why=f"critic {best['review']['overall']}"
                                         + (f"; blocked: {was_blocked[0][:90]}" if was_blocked else ""))],
                chosen="rewrite" if better else "original",
                rule="a clean rewrite replaces a script that fails a blocking fact check; otherwise only an "
                     "approved rewrite the director scores higher")
            if better:
                points, breakdown = scoring.draft_points(new_review, checks_value)
                best = {**best, "script": new_sc, "review": new_review, "checks_failed": failed,
                        "points": points, "breakdown": breakdown, "director_rewrite": True}
                ctx.decisions.score("script", points, breakdown,
                                    "; ".join(failed) or "all script checks passed (director's rewrite)")
                story = new_story
                ctx.log(f"Director: kept the rewrite ({story['points']:.0f} points): {new_sc['hook']}")
            else:
                ctx.log("Director: kept the original script")
    ctx.director_story = story
    _, breakdown = director._weighted(story["scores"], director.STORY_WEIGHTS)
    ctx.decisions.score("director", story["points"], breakdown, story.get("big_picture", "")[:140])
    ctx.step("Director review", "done", f"{story['points']:.0f}/100 · {story['verdict']}")
    return {**best, "director": {"verdict": story["verdict"], "points": story["points"]}}


def _drafts(cands: list[dict]) -> list[dict]:
    return [{"topic": c["topic"]["topic"], "revision": c["revision"],
             "provider": c.get("provider"), "script": c["script"], "review": c["review"],
             "points": c.get("points"), "checks_failed": c.get("checks_failed", [])}
            for c in cands]


def _candidate_name(c: dict) -> str:
    return f"T{c.get('topic_index', 0) + 1} {c['topic']['topic'][:32]} · {c.get('provider')} v{c['revision'] + 1}"


def pick_final(ctx, candidates: list[dict]) -> dict:
    """Choose the script to render: critic-approved drafts first, then the most points.

    Final points = draft points 70% + research points 15% + topic points 15%, so a slightly
    weaker draft with solid research can beat a strong draft built on thin research.
    """
    any_approved = any(c.get("approved", True) for c in candidates)
    options = []
    for c in candidates:
        research_pts = ((c["topic"].get("research") or {}).get("points") or {}).get("points", 0)
        topic_pts = c["topic"].get("points", 50)
        pts, breakdown = scoring.final_points(c.get("points", c["review"]["overall"]), research_pts, topic_pts)
        c["final_points"] = pts
        ineligible = any_approved and not c.get("approved", True)
        why = f"critic {c['review']['overall']} {c['review']['verdict']}"
        if ineligible:
            why += "; not approved while another draft is"
        options.append(decisions_mod.option(_candidate_name(c), pts, breakdown, why=why, rejected=ineligible))
    best = max((c for c in candidates if c.get("approved", True) or not any_approved),
               key=lambda c: c["final_points"])
    decisions_mod.decide(ctx, "critic", "final script", options, chosen=_candidate_name(best),
                         rule="critic-approved drafts first, then highest points "
                              "(draft 70% + research 15% + topic 15%)", detail_lines=5)
    return best


def _do_upload(ctx: Ctx, reel_id: int):
    reel = db.q1("SELECT * FROM reels WHERE id=?", (reel_id,))
    with _upload_lock, power.keep_awake(ctx.cfg.get("scheduler", {}).get("keep_awake", True)):
        ctx.begin("upload")
        ctx.step("Human approval", "done",
                 "auto-publish" if ctx.cfg["upload"].get("auto_publish") else "approved")
        ctx.step("Publish", "running", "uploading to Instagram")
        db.update("reels", {"id": reel_id}, status="uploading")
        caption = f"{reel['caption']}\n.\n.\n{reel['hashtags']}"
        try:
            res = upload.upload(ctx, reel["video_path"], caption)
            db.update("reels", {"id": reel_id}, status="published", published_at=db.now())
            ctx.step("Publish", "done", "published")
            ctx.end("upload", res)
            db.update("runs", {"id": ctx.run_id}, status="published", finished=db.now())
            events.publish("run", run_id=ctx.run_id, status="published")
            ctx.log("Published to Instagram 🎉")
        except Exception as e:
            ctx.fail_open_steps("upload")
            db.update("reels", {"id": reel_id}, status="failed")
            ctx.log(f"Upload failed: {e}", "error")
            ctx.step("Publish", "failed", str(e)[:80])
            ctx.end("upload", {"error": str(e)}, status="failed")
            db.update("runs", {"id": ctx.run_id}, status="failed", error=f"upload: {e}"[:500])
            events.publish("run", run_id=ctx.run_id, status="failed")


def approve(reel_id: int, caption: str | None = None, hashtags: str | None = None) -> bool:
    """Approve a reel and move it to Ready for Upload. Does not publish it."""
    reel = db.q1("SELECT * FROM reels WHERE id=?", (reel_id,))
    if not reel or reel["status"] != "awaiting_approval":
        return False
    if caption is not None:
        db.update("reels", {"id": reel_id}, caption=caption)
    if hashtags is not None:
        db.update("reels", {"id": reel_id}, hashtags=hashtags)
    ctx = Ctx(reel["run_id"], config.load(), Path(reel["video_path"]).parent)
    ctx.step("Human approval", "done", "approved")
    ctx.step("Publish", "pending", "waiting in Ready for Upload")
    db.update("reels", {"id": reel_id}, status="ready_for_upload")
    db.update("stages", {"run_id": reel["run_id"], "stage": "upload"}, status="waiting")
    db.update("runs", {"id": reel["run_id"]}, status="ready_for_upload")
    events.publish("stage", run_id=reel["run_id"], stage="upload", status="waiting")
    events.publish("run", run_id=reel["run_id"], status="ready_for_upload")
    return True


def publish(reel_id: int, caption: str | None = None, hashtags: str | None = None) -> bool:
    """Start the Instagram upload for a reel already in Ready for Upload."""
    reel = db.q1("SELECT * FROM reels WHERE id=?", (reel_id,))
    if not reel or reel["status"] not in ("ready_for_upload", "failed"):
        return False
    if caption is not None:
        db.update("reels", {"id": reel_id}, caption=caption)
    if hashtags is not None:
        db.update("reels", {"id": reel_id}, hashtags=hashtags)
    cfg = config.load()
    ctx = Ctx(reel["run_id"], cfg, Path(reel["video_path"]).parent)
    threading.Thread(target=_do_upload, args=(ctx, reel_id), daemon=True).start()
    return True


def reject(reel_id: int):
    reel = db.q1("SELECT * FROM reels WHERE id=?", (reel_id,))
    if reel and reel["status"] in ("awaiting_approval", "ready_for_upload", "failed"):
        Ctx(reel["run_id"], config.load(), Path(reel["video_path"]).parent).step(
            "Human approval", "failed", "rejected by you", stage="upload")
        db.update("reels", {"id": reel_id}, status="rejected")
        db.update("stages", {"run_id": reel["run_id"], "stage": "upload"}, status="skipped")
        db.update("runs", {"id": reel["run_id"]}, status="rejected")
        events.publish("run", run_id=reel["run_id"], status="rejected")


# ───────────────────────────── scheduler

def _scheduler_loop():
    last = 0.0
    while True:
        time.sleep(30)
        try:
            cfg = config.load()["scheduler"]
            if not cfg.get("enabled"):
                continue
            if time.time() - last < cfg["every_hours"] * 3600:
                continue
            if _reels_today() >= cfg["max_reels_per_day"]:
                continue
            if start_run("scheduler"):
                last = time.time()
        except Exception as e:
            log.error("scheduler: %s", e)


def next_scheduled() -> float | None:
    cfg = config.load()["scheduler"]
    if not cfg.get("enabled"):
        return None
    r = db.q1("SELECT started FROM runs WHERE trigger='scheduler' ORDER BY id DESC LIMIT 1")
    base = r["started"] if r else time.time()
    return base + cfg["every_hours"] * 3600


def start_scheduler():
    threading.Thread(target=_scheduler_loop, daemon=True, name="scheduler").start()

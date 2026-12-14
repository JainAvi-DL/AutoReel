"""Runs the stages in order, records everything, and streams progress to the dashboard.

  trends -> script <-> critic (revision loop, best of N topics) -> video -> metadata
         -> approval gate (unless auto_publish) -> upload
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
import traceback
from pathlib import Path

from . import config, db, events, llm, research
from .stages import critic, metadata, script, trends, upload, video

log = logging.getLogger("reelforge")
STAGES = ["trends", "script", "critic", "video", "metadata", "upload"]
_run_lock = threading.Lock()
_upload_lock = threading.Lock()


class Ctx:
    def __init__(self, run_id: int, cfg: dict, workdir: Path):
        self.run_id, self.cfg, self.workdir = run_id, cfg, workdir
        self.stage = "init"
        self.steps: dict[str, list[dict]] = {}
        for r in db.q("SELECT stage, steps FROM stages WHERE run_id=?", (run_id,)):
            if r["steps"]:
                self.steps[r["stage"]] = json.loads(r["steps"])

    def step(self, label: str, status: str = "running", detail: str = "", stage: str | None = None):
        """Sub-step inside a stage (shown as a row inside the stage box on the pipeline board)."""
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
        db.insert("logs", run_id=self.run_id, ts=db.now(), level=level, stage=self.stage, msg=msg)
        events.publish("log", run_id=self.run_id, stage=self.stage, level=level, msg=msg)
        getattr(log, "warning" if level == "warn" else level if level in ("info", "error") else "info")(
            "[run %s][%s] %s", self.run_id, self.stage, msg)

    def progress(self, pct: int, note: str = ""):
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


def _draft(ctx: Ctx, topic: dict, ti: int, total_topics: int, rev: int, provider: str | None,
          judge: str | None, insights: dict, candidates: list[dict],
          feedback: list[str] | None = None, previous: dict | None = None):
    """Write one draft, score it with the same judge, and record the result."""
    short = topic["topic"][:34]
    label = (f"T{ti + 1} · {provider} · {short}" if provider and rev == 0 else
             f"T{ti + 1} v{rev + 1} · {provider} · {short}" if provider else
             f"T{ti + 1}{f' v{rev + 1}' if rev else ''} · {short}")
    ctx.stage = "script"
    ctx.step(label, "running", f"writing with {provider or 'active provider'}…")
    ctx.progress(int(100 * ti / max(total_topics, 1)),
                 f"writing '{topic['topic']}' (draft {rev + 1})")
    sc, src = script.write(ctx, topic, feedback=feedback, previous=previous, provider=provider)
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
    if src != "offline" or provider is None:
        candidates.append({"topic": topic, "script": sc, "review": review, "revision": rev,
                           "provider": provider or src})
        ctx.partial("critic", {"drafts": _drafts(candidates)})
    return sc, src, review, csrc, ok


def _run(run_id: int):
    cfg = config.load()
    workdir = config.OUTPUT / f"run_{run_id:04d}"
    workdir.mkdir(parents=True, exist_ok=True)
    ctx = Ctx(run_id, cfg, workdir)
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
                        ctx, topic, ti, len(tr["topics"]), 0, provider, judge, insights, candidates)
                    if src_p != "offline":
                        results.append({"provider": provider, "script": sc_p, "review": review_p,
                                        "src": src_p, "csrc": csrc_p, "ok": ok_p})
                    else:
                        ctx.log(f"Contest: {provider} returned an offline template; excluded", "warn")
                if results:
                    best_round = max(results, key=lambda r: r["review"]["overall"])
                    top = [r for r in results
                           if r["review"]["overall"] == best_round["review"]["overall"]]
                    if len(results) == 1:
                        basis = f"only {best_round['provider']} returned an AI draft"
                    elif len(top) == 1:
                        runner = max((r for r in results if r is not best_round),
                                     key=lambda r: r["review"]["overall"])
                        margin = best_round["review"]["overall"] - runner["review"]["overall"]
                        basis = (f"higher critic score ({best_round['review']['overall']} vs "
                                 f"{runner['review']['overall']}, +{margin})")
                    else:
                        basis = (f"tied at {best_round['review']['overall']}/100; "
                                 f"chose {best_round['provider']} by configured order")
                    ctx.log(
                        f"Model contest winner for '{topic['topic']}': {best_round['provider']} "
                        f"({best_round['review']['overall']}/100). Basis: {basis}. "
                        f"Judge: {judge_label}.")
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
        best = max(candidates, key=lambda c: c["review"]["overall"])
        ctx.step("Pick winner", "done",
                 f"{best.get('provider', 'auto')} · {best['topic']['topic'][:30]} · "
                 f"{best['review']['overall']}", stage="critic")
        ctx.log(f"Final script selection: '{best['topic']['topic']}' via {best.get('provider', 'auto')} "
                f"with {best['review']['overall']}/100")
        ctx.stage = "script"
        ctx.end("script", {"winner": best["script"], "topic": best["topic"],
                           "drafts": len(candidates), "winner_provider": best.get("provider")})
        ctx.stage = "critic"
        passed = (best["review"]["overall"] >= cfg["critic"]["min_score"]
                  and best["review"]["verdict"] == "approve")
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
                reason = (f"Best script scored {best_score}/100 but its verdict was "
                          f"'{best['review']['verdict']}' after all revisions; run rejected because "
                          "the critic did not approve it")
            ctx.log(reason, "warn")
            for s in ("video", "metadata", "upload"):
                ctx.end(s, {}, status="skipped")
            db.update("runs", {"id": run_id}, status="rejected", finished=db.now())
            events.publish("run", run_id=run_id, status="rejected")
            return
        ctx.log(f"Winner: '{best['topic']['topic']}' ({best['review']['overall']}/100) "
                f"via {best.get('provider', 'auto')}")
        topic, sc, review = best["topic"], best["script"], best["review"]

        # 4 ─ Video
        ctx.begin("video")
        vid = video.render(ctx, topic, sc, title=sc["hook_on_screen"])
        ctx.end("video", vid)

        # 5 ─ Metadata
        ctx.begin("metadata")
        meta = metadata.run(ctx, topic, sc, insights)
        ctx.end("metadata", meta)
        (workdir / "caption.txt").write_text(meta["full_caption"], encoding="utf-8")
        (workdir / "script.json").write_text(json.dumps({"topic": topic, "script": sc, "review": review,
                                                         "metadata": meta,
                                                         "provider": best.get("provider")},
                                                        indent=2, ensure_ascii=False),
                                             encoding="utf-8")

        reel_id = db.insert(
            "reels", run_id=run_id, created=db.now(), topic=topic["topic"], category=topic.get("category"),
            hook=sc["hook"], hook_style=sc["hook_style"], script=json.dumps(sc, ensure_ascii=False),
            title=meta["title"], caption=meta["caption"], hashtags=" ".join(meta["hashtags"]),
            duration=vid["duration"], video_path=vid["video_path"], thumb_path=vid["thumb_path"],
            critic_score=review["overall"], predicted_views=review["predicted_views"], status="awaiting_approval")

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
    except Exception as e:
        ctx.log(f"{type(e).__name__}: {e}", "error")
        log.debug(traceback.format_exc())
        ctx.fail_open_steps(ctx.stage)
        db.update("stages", {"run_id": run_id, "stage": ctx.stage}, status="failed", finished=db.now())
        db.update("runs", {"id": run_id}, status="failed", error=str(e)[:500], finished=db.now())
        events.publish("stage", run_id=run_id, stage=ctx.stage, status="failed")
        events.publish("run", run_id=run_id, status="failed")
    finally:
        _run_lock.release()


def _drafts(cands: list[dict]) -> list[dict]:
    return [{"topic": c["topic"]["topic"], "revision": c["revision"],
             "provider": c.get("provider"), "script": c["script"], "review": c["review"]}
            for c in cands]


def _do_upload(ctx: Ctx, reel_id: int):
    reel = db.q1("SELECT * FROM reels WHERE id=?", (reel_id,))
    with _upload_lock:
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

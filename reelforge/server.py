"""Dashboard backend: REST + Server-Sent Events over the pipeline."""
from __future__ import annotations

import asyncio
import json
import queue
import statistics
import threading
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

from . import config, db, events, llm, net, orchestrator
from .stages import critic

app = FastAPI(title="ReelForge")
STATIC = Path(__file__).parent / "static"


@app.on_event("startup")
def _startup():
    db.init()
    net.install()  # IPv4 only when the network drops IPv6 (phone hotspots): ~21 s saved per address
    orchestrator.start_scheduler()
    threading.Thread(target=llm.available, daemon=True).start()  # warm the credential check


@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _run_detail(run_id: int) -> dict | None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        return None
    stages = db.q("SELECT * FROM stages WHERE run_id=?", (run_id,))
    order = {s: i for i, s in enumerate(orchestrator.STAGES)}
    for s in stages:
        s["output"] = json.loads(s["output"]) if s["output"] else None
        s["steps"] = json.loads(s["steps"]) if s.get("steps") else []
    run["stages"] = sorted(stages, key=lambda s: order.get(s["stage"], 99))
    run["logs"] = db.q("SELECT ts, level, stage, msg FROM logs WHERE run_id=? ORDER BY id", (run_id,))
    run["reel"] = db.q1("SELECT * FROM reels WHERE run_id=?", (run_id,))
    run["decisions"] = _decisions(run_id)
    return run


def _decisions(run_id: int) -> dict:
    path = config.OUTPUT / f"run_{run_id:04d}" / "decisions.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"records": [], "scorecard": {}}
    except (OSError, ValueError):
        return {"records": [], "scorecard": {}}


@app.get("/api/runs/{run_id}/decisions")
def run_decisions(run_id: int):
    return _decisions(run_id)


@app.get("/api/library")
def asset_library():
    """Free asset library status, style packs and motion presets (Settings and Studio)."""
    from . import library, styles

    return {"status": library.status(), "packs": styles.summary(), "motion": styles.MOTION,
            "fonts_css": "/api/library/fonts/fonts.css" if library.fonts_css_uri() else None}


@app.get("/api/library/fonts/{name:path}")
def library_font(name: str):
    """Serve fonts.css and the font files (for the Studio preview). Nothing outside the fonts folder."""
    from . import library

    root = (library.LIBRARY / "fonts").resolve()
    path = (root / name).resolve()
    if root not in path.parents or not path.is_file() or path.suffix not in (".css", ".woff2"):
        raise HTTPException(404)
    return FileResponse(path, media_type="text/css" if path.suffix == ".css" else "font/woff2")


@app.get("/api/state")
def state():
    cfg = config.load()
    runs = db.q("SELECT status, started, finished FROM runs")
    reels = db.q("SELECT status, views, critic_score FROM reels")
    done = [r for r in runs if r["finished"] and r["status"] in ("published", "awaiting_approval", "ready_for_upload")]
    latest = db.q1("SELECT id FROM runs ORDER BY id DESC LIMIT 1")
    views = [r["views"] for r in reels if r["views"]]
    return {
        "running": orchestrator.is_running(),
        "llm": llm.status(),
        "pexels": bool(config.env("PEXELS_API_KEY")),
        "kpis": {
            "runs": len(runs),
            "success_rate": round(100 * len(done) / len(runs)) if runs else 0,
            "published": sum(r["status"] == "published" for r in reels),
            "awaiting": sum(r["status"] == "awaiting_approval" for r in reels),
            "ready": sum(r["status"] in ("ready_for_upload", "failed") for r in reels),
            "avg_score": round(statistics.mean([r["critic_score"] for r in reels if r["critic_score"]]), 1) if reels else 0,
            "total_views": sum(views),
            "avg_render_min": round(statistics.mean([(r["finished"] - r["started"]) / 60 for r in done]), 1) if done else 0,
        },
        "scheduler": {**cfg["scheduler"], "next_run": orchestrator.next_scheduled()},
        "latest_run": _run_detail(latest["id"]) if latest else None,
        "stages": orchestrator.STAGES,
        "config": cfg,
    }


@app.post("/api/run")
def run_now():
    rid = orchestrator.start_run("manual")
    if rid is None:
        raise HTTPException(409, "A run is already in progress")
    return {"run_id": rid}


@app.post("/api/runs/{run_id}/stop")
def stop_run(run_id: int):
    """Stop a run that is still preparing (Studio and dashboard Stop buttons)."""
    if not orchestrator.stop_run(run_id):
        raise HTTPException(409, "That run is not running")
    return {"run_id": run_id, "status": "stopping"}


@app.get("/api/runs")
def runs():
    """Recent runs (also used by the pipeline board's run picker)."""
    return db.q("""SELECT r.*, re.topic, re.critic_score, re.id AS reel_id FROM runs r
                   LEFT JOIN reels re ON re.run_id = r.id ORDER BY r.id DESC LIMIT 50""")


@app.get("/api/runs/{run_id}")
def run_detail(run_id: int):
    d = _run_detail(run_id)
    if not d:
        raise HTTPException(404)
    return d


@app.get("/api/reels")
def reels(status: str | None = None):
    if status:
        return db.q("SELECT * FROM reels WHERE status=? ORDER BY id DESC", (status,))
    return db.q("SELECT * FROM reels ORDER BY id DESC LIMIT 100")


@app.post("/api/reels/{reel_id}/approve")
def approve(reel_id: int, body: dict = Body(default={})):
    if not orchestrator.approve(reel_id, body.get("caption"), body.get("hashtags")):
        raise HTTPException(400, "Reel is not awaiting approval")
    return {"ok": True, "status": "ready_for_upload"}


@app.post("/api/reels/{reel_id}/publish")
def publish(reel_id: int, body: dict = Body(default={})):
    if not orchestrator.publish(reel_id, body.get("caption"), body.get("hashtags")):
        raise HTTPException(400, "Reel is not ready for upload")
    return {"ok": True}


@app.post("/api/reels/{reel_id}/reject")
def reject(reel_id: int):
    orchestrator.reject(reel_id)
    return {"ok": True}


@app.post("/api/reels/{reel_id}/metrics")
def metrics(reel_id: int, body: dict = Body(...)):
    """Record real performance numbers; the critic learns from these on the next run."""
    fields = {k: int(body[k]) for k in ("views", "likes", "comments", "shares", "saves")
              if body.get(k) not in (None, "")}
    if "post_url" in body:
        fields["post_url"] = body["post_url"]
    if not fields:
        raise HTTPException(400, "nothing to update")
    reel = db.q1("SELECT status FROM reels WHERE id=?", (reel_id,))
    if reel and reel["status"] != "published":
        fields["status"] = "published"  # posted manually outside the pipeline
        fields["published_at"] = db.now()
    db.update("reels", {"id": reel_id}, metrics_updated=db.now(), **fields)
    return {"ok": True}


@app.get("/api/media/{reel_id}/{kind}")
def media(reel_id: int, kind: str):
    reel = db.q1("SELECT video_path, thumb_path FROM reels WHERE id=?", (reel_id,))
    if not reel:
        raise HTTPException(404)
    p = Path(reel["video_path"] if kind == "video" else reel["thumb_path"])
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/runs/{run_id}/video")
def run_video(run_id: int):
    p = (config.OUTPUT / f"run_{run_id:04d}" / "reel.mp4")
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/studio", response_class=HTMLResponse)
def studio():
    return (STATIC / "studio.html").read_text(encoding="utf-8")


@app.get("/api/runs/{run_id}/asset/{name}")
def run_asset(run_id: int, name: str):
    """Per-run image assets (scene background thumbnails, thumbnail) for the Studio."""
    if "/" in name or "\\" in name or ".." in name or not name.endswith((".jpg", ".png")):
        raise HTTPException(404)
    p = config.OUTPUT / f"run_{run_id:04d}" / name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/runs/{run_id}/preview")
def run_preview(run_id: int):
    p = (config.OUTPUT / f"run_{run_id:04d}" / "preview.jpg")
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "no-store"})


@app.get("/api/shot")
def shot(path: str):
    p = Path(path).resolve()
    if config.OUTPUT.resolve() not in p.parents or p.suffix != ".png" or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/analytics")
def analytics():
    rows = db.q("SELECT * FROM reels WHERE status != 'rejected' ORDER BY id")
    return {
        "reels": [{"id": r["id"], "topic": r["topic"], "score": r["critic_score"], "views": r["views"],
                   "likes": r["likes"], "created": r["created"], "status": r["status"],
                   "hook_style": r["hook_style"]} for r in rows],
        "insights": critic.history_insights(),
    }


@app.get("/api/trends")
def trends_latest():
    r = db.q1("SELECT MAX(run_id) rid FROM trends")
    if not r or r["rid"] is None:
        return []
    return db.q("SELECT source, title, score, url FROM trends WHERE run_id=? ORDER BY score DESC LIMIT 25", (r["rid"],))


@app.get("/api/config")
def get_config():
    return config.load()


@app.get("/api/models")
def available_models(provider: str = "gemini"):
    return llm.list_models(provider)


@app.post("/api/config")
def set_config(patch: dict = Body(...)):
    cfg = config.update(patch)
    llm.reset()
    return cfg


@app.post("/api/login-browser")
def login_browser():
    from .stages import upload

    threading.Thread(target=upload.open_login_browser, daemon=True).start()
    return {"ok": True}


@app.get("/api/events")
async def sse():
    q = events.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    msg = await asyncio.to_thread(q.get, True, 15)
                    yield f"data: {msg}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

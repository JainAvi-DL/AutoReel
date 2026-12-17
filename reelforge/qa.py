"""QA reviewer: a checklist with points after every stage.

Each stage hands its checks to ``review``. A check is a dict:

    {"name": "every topic has a trend link", "ok": True, "points": 100, "weight": 1.0,
     "detail": "3 of 3", "blocking": False}

``points`` is 0-100 for how well the check passed (partial credit is allowed), ``blocking``
marks a failure a human must look at before approving. The review is logged like every other
decision ("[points] qa · script QA: ..."), saved to ``qa.json`` in the run folder, and failed
blocking checks become review flags in the Approval queue.

The checks themselves are plain Python (no AI): they are fast, free and give the same answer
every time. The director (stages/director.py) is the AI reviewer that judges the big picture.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from . import decisions


def check(name: str, ok: bool, detail: str = "", points: float | None = None, weight: float = 1.0,
          blocking: bool = False) -> dict:
    """One QA check; ``points`` defaults to 100 when it passed and 0 when it failed."""
    pts = (100.0 if ok else 0.0) if points is None else max(0.0, min(100.0, float(points)))
    return {"name": name, "ok": bool(ok), "points": round(pts, 1), "weight": float(weight),
            "detail": detail, "blocking": bool(blocking and not ok)}


def review(ctx, stage: str, checks: list[dict]) -> dict:
    """Score, log and save one stage's checks. Returns the stage report."""
    checks = [c for c in checks if c]
    total_w = sum(c["weight"] for c in checks) or 1.0
    points = round(sum(c["points"] * c["weight"] for c in checks) / total_w, 1)
    passed = [c for c in checks if c["ok"]]
    failed = [c for c in checks if not c["ok"]]
    report = {"stage": stage, "points": points, "passed": len(passed), "total": len(checks),
              "failed": [f"{c['name']}: {c['detail']}" if c["detail"] else c["name"] for c in failed],
              "blocking": [f"{c['name']}: {c['detail']}" if c["detail"] else c["name"]
                           for c in failed if c["blocking"]],
              "checks": checks}
    if checks:
        options = [decisions.option(c["name"], c["points"], why=c["detail"][:160], rejected=not c["ok"])
                   for c in checks]
        decisions.decide(ctx, "qa", f"{stage} QA", options, chosen=[c["name"] for c in passed],
                         rule=f"QA reviewer: {len(passed)}/{len(checks)} checks passed · {points:g}/100",
                         detail_lines=len(checks))
    workdir = getattr(ctx, "workdir", None)
    if workdir is not None:
        path = Path(workdir) / "qa.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            data = {}
        data[stage] = report
        try:
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return report


def load(workdir: Path) -> dict:
    """Every stage report of a run (``{}`` when QA never ran)."""
    try:
        return json.loads((Path(workdir) / "qa.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def flags(workdir: Path) -> list[str]:
    """Review flags for the Approval queue: every failed blocking check, by stage."""
    out = []
    for stage, rep in load(workdir).items():
        for item in rep.get("blocking") or []:
            out.append(f"QA ({stage}): {item[:200]}")
    return out


# ---------------------------------------------------------------- stage checklists

def trends_checks(result: dict, topics: list[dict]) -> list[dict]:
    counts = result.get("source_counts") or {}
    dead = [name for name, n in counts.items() if n == 0]
    linked = [t for t in topics if t.get("url")]
    researched = [t for t in topics if len((t.get("research") or {}).get("facts") or []) >= 4]
    off = sum(1 for t in topics for r in (t.get("research") or {}).get("rejected") or []
              if str(r.get("reason", "")).startswith("different subject"))
    novelty = [t for t in topics if (t.get("points_breakdown") and any(
        b.get("criterion") == "novelty" and b.get("value", 100) < 50 for b in t["points_breakdown"]))]
    return [
        check("enough topics", len(topics) >= 3, f"{len(topics)} topics", points=100 * min(len(topics), 3) / 3),
        check("trend sources answered", not dead, f"no signals from {', '.join(dead)}" if dead else
              f"{len(counts)} sources", points=100 * (len(counts) - len(dead)) / max(1, len(counts)), weight=0.5),
        check("every topic has a trend link", len(linked) == len(topics), f"{len(linked)} of {len(topics)}",
              points=100 * len(linked) / max(1, len(topics))),
        check("research: 4+ facts per topic", len(researched) == len(topics), f"{len(researched)} of {len(topics)}",
              points=100 * len(researched) / max(1, len(topics)), weight=1.5),
        check("topics are new for the channel", not novelty,
              f"close to a recent reel: {', '.join(t['topic'][:40] for t in novelty)}" if novelty else "all new",
              points=100 - 30 * len(novelty), weight=0.5),
        check("off-subject research pages removed", True, f"{off} page(s) about another subject rejected",
              weight=0.25),
    ]


def script_checks(script: dict, failed_checks: list[str], review: dict, cfg: dict) -> list[dict]:
    from . import factcheck, scoring

    texts = [t for _, t in scoring.script_texts(script)]
    language = str(cfg.get("channel", {}).get("language", "")).strip().lower()
    share = factcheck.hindi_share(texts)
    blocking = [f for f in failed_checks if f.startswith(scoring.BLOCKING_CHECKS)]
    other = [f for f in failed_checks if f not in blocking]
    words = sum(len(t.split()) for t in texts)
    return [
        check("facts match the research", not any(f.startswith((scoring.NUMBER_FAIL, scoring.CURRENCY_FAIL,
                                                                 scoring.FIRST_PERSON_FAIL)) for f in failed_checks),
              "; ".join(f[:120] for f in failed_checks if f.startswith((scoring.NUMBER_FAIL, scoring.CURRENCY_FAIL,
                                                                           scoring.FIRST_PERSON_FAIL))) or "all match",
              weight=2.0, blocking=True),
        check("channel language", language not in ("hindi", "hinglish") or share >= scoring.MIN_HINDI_SHARE,
              f"Hindi word share {share:.2f}", weight=1.5, blocking=True),
        check("no blocking script checks", not blocking, "; ".join(b[:100] for b in blocking) or "none",
              weight=1.5, blocking=True),
        check("other script checks", not other, "; ".join(o[:100] for o in other) or "all passed",
              points=max(0, 100 - 25 * len(other))),
        check("critic approved", review.get("verdict") == "approve",
              f"{review.get('overall')}/100 · {review.get('verdict')}", points=review.get("overall", 0)),
        check("length", words >= 60, f"{words} words on screen and spoken", weight=0.5),
    ]


def visual_checks(plan: list[dict], beats: list[list], scenes: list[dict]) -> list[dict]:
    entries = [e for e in plan if e]
    kinds = [e["kind"] for e in entries]
    multi = [(e, len(beats[e["scene_index"]])) for e in entries if e["scene_index"] < len(beats)]
    total_beats = sum(n for _, n in multi)
    pictures = sum(min(n, 1 + len(e.get("alternates") or [])) for e, n in multi)
    held = [scenes[e["scene_index"]].get("title", "")[:30] for e, n in multi
            if n >= 3 and 1 + len(e.get("alternates") or []) == 1]
    headline_share = kinds.count("headline") / max(1, len(kinds))
    concept = kinds.count("concept")
    data_kinds = {"number_card", "bar_chart", "line_chart", "table", "timeline", "process", "versus", "map",
                  "source_page", "model3d", "terminal"}
    return [
        check("every beat changes the picture", pictures >= total_beats, f"{pictures} of {total_beats} beats",
              points=100 * pictures / max(1, total_beats), weight=1.5),
        check("no card held for 3+ beats", not held, ", ".join(held) or "none", weight=1.0),
        check("not mostly headlines", headline_share <= 0.5, f"{kinds.count('headline')} of {len(kinds)} scenes",
              points=100 - max(0, headline_share - 0.5) * 200),
        check("generic concept diagrams", concept * 2 < max(1, len(kinds)), f"{concept} of {len(kinds)} scenes",
              weight=0.5),
        check("at least one data or explainer visual", any(k in data_kinds for k in kinds),
              ", ".join(sorted(set(kinds) & data_kinds)) or "only headlines/concepts"),
    ]


def metadata_checks(meta: dict, cfg: dict) -> list[dict]:
    caption, title, tags = meta.get("caption", ""), meta.get("title", ""), meta.get("hashtags") or []
    problems = meta.get("problems") or []
    return [
        check("caption facts match the script", not problems, "; ".join(p[:120] for p in problems) or "all match",
              weight=2.0, blocking=True),
        check("caption length", 80 <= len(caption) <= 2200, f"{len(caption)} characters (Instagram allows 2,200)"),
        check("caption ends with a question", "?" in caption[-140:], "asks viewers to comment", weight=0.5),
        check("title length", 0 < len(title) <= 70, f"{len(title)} characters", weight=0.5),
        check("hashtag count", 3 <= len(tags) <= 30, f"{len(tags)} tags (Instagram allows 30)", weight=0.5),
        check("written by an AI model", meta.get("source") != "offline", f"source {meta.get('source')}",
              weight=0.5),
    ]


# ---------------------------------------------------------------- render QA (reads the finished video)

def video_stats(path: Path, ffmpeg: str, sample_fps: float = 2.0) -> dict:
    """Duration, streams, black frames and frozen stretches of a finished MP4.

    Frames are decoded at ``sample_fps`` in 54x96 grey, so a 60 s reel takes about a second.
    """
    probe = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, timeout=60)
    info = probe.stderr.decode(errors="ignore")
    duration = 0.0
    for line in info.splitlines():
        if "Duration:" in line:
            hms = line.split("Duration:")[1].split(",")[0].strip()
            try:
                h, m, s = hms.split(":")
                duration = int(h) * 3600 + int(m) * 60 + float(s)
            except ValueError:
                pass
    res = subprocess.run([ffmpeg, "-loglevel", "error", "-i", str(path), "-vf",
                          f"fps={sample_fps},scale=54:96,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=300)
    frames = np.frombuffer(res.stdout, dtype=np.uint8)
    frames = frames[: len(frames) // (54 * 96) * (54 * 96)].reshape(-1, 96, 54).astype(np.float32)
    black = int(np.sum(frames.mean(axis=(1, 2)) < 10)) if len(frames) else 0
    frozen_run = longest = 0
    for k in range(1, len(frames)):
        if np.abs(frames[k] - frames[k - 1]).mean() < 0.4:
            frozen_run += 1
            longest = max(longest, frozen_run)
        else:
            frozen_run = 0
    return {"duration": round(duration, 2), "has_audio": "Audio:" in info, "has_video": "Video:" in info,
            "frames_sampled": int(len(frames)), "black_frames": black,
            "longest_still": round(longest / sample_fps, 1), "size_mb": round(Path(path).stat().st_size / 1e6, 1)}


MAX_WORDS_PER_SECOND = 7.0   # TTS speaks ~2.5-3.5 words/s; more means the word timings are wrong


def sync_stats(times: list[tuple[float, float]], heard_end: float, window: int = 8) -> dict:
    """How well the word timings follow the voice: the fastest 8-word stretch and how much
    of the voice the words cover (run 26: 30 words in 5 s, then 9 words over 18 s)."""
    if len(times) < window or heard_end <= 0:
        return {"fastest": 0.0, "coverage": 1.0}
    fastest = max(window / max(0.05, times[i + window - 1][1] - times[i][0]) for i in range(len(times) - window + 1))
    return {"fastest": round(fastest, 1), "coverage": round(min(1.0, times[-1][1] / heard_end), 2)}


def sync_check(stats: dict) -> dict:
    ok = stats["fastest"] <= MAX_WORDS_PER_SECOND and stats["coverage"] >= 0.85
    return check("words follow the voice", ok,
                 f"fastest {stats['fastest']} words/s (max {MAX_WORDS_PER_SECOND:g}), words cover "
                 f"{stats['coverage']:.0%} of the voice", weight=1.5)


def render_checks(stats: dict, expected: float, max_still: float = 4.5, sync: dict | None = None) -> list[dict]:
    minutes = max(stats["duration"], 1.0) / 60
    extra = [sync_check(sync)] if sync else []
    return extra + [
        check("video and audio streams", stats["has_video"] and stats["has_audio"],
              "both present" if stats["has_audio"] else "no audio track", blocking=True, weight=2.0),
        check("duration matches the voice", abs(stats["duration"] - expected) <= 0.6,
              f"{stats['duration']}s vs {expected:.1f}s planned", blocking=True),
        check("no black frames", stats["black_frames"] == 0, f"{stats['black_frames']} black frame(s) sampled"),
        check("no frozen picture", stats["longest_still"] <= max_still,
              f"longest still stretch {stats['longest_still']}s", weight=1.0),
        check("file size", stats["size_mb"] / minutes <= 60, f"{stats['size_mb']} MB ({stats['size_mb'] / minutes:.0f} MB/min)",
              weight=0.5),
    ]

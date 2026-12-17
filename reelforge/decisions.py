"""Decision records and points: why each choice was made, at every stage.

Every choice in the pipeline (topic, research page, script draft, visual, theme, renderer)
is recorded as a *decision*: the options that were considered, the points each one got
and from which criteria, the rule used to pick, the winner and the margin over the
runner-up. Records go to the run log, to ``decisions.json`` in the run folder, and live
to the dashboard.

Points are on a 0-100 scale. A breakdown entry is ``value x weight = points``, so the
points of an option are the sum of its breakdown. ``reason`` fields hold short
explanations written by the models (e.g. the critic's reasoning) or by the checks.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

# The reel scorecard: how much each part counts towards the overall reel score.
DEFAULT_WEIGHTS = {"topic": 15, "research": 15, "script": 25, "visuals": 20, "pacing": 10, "sound": 5, "director": 10}
DEFAULT_FLAG_BELOW = 60


def parts(**criteria: tuple[float, float]) -> tuple[float, list[dict]]:
    """Weighted points from ``name=(value_0_to_100, weight)``. Returns (total, breakdown)."""
    breakdown, total = [], 0.0
    for name, (value, weight) in criteria.items():
        value = max(0.0, min(100.0, float(value)))
        pts = value * weight
        total += pts
        breakdown.append({"criterion": name.replace("_", " "), "value": round(value, 1),
                          "weight": round(weight, 3), "points": round(pts, 1)})
    return round(total, 1), breakdown


def option(name: str, points: float, breakdown: list[dict] | None = None, why: str = "",
           rejected: bool = False, **extra) -> dict:
    return {"name": name, "points": round(float(points), 1), "breakdown": breakdown or [],
            "why": why, "rejected": rejected, **extra}


def formula(opt: dict) -> str:
    """'77.0 = critic 77×0.7 + checks 90×0.3' for one option."""
    if not opt.get("breakdown"):
        return f"{opt['points']:.1f}"
    terms = " + ".join(
        f"{b['criterion']} {b['value']:g}" + (f"×{b['weight']:g}" if b["weight"] != 1 else "")
        for b in opt["breakdown"])
    return f"{opt['points']:.1f} = {terms}"


class Decisions:
    """Collects decision records and the scorecard for one run."""

    def __init__(self, path: Path | None = None, log=None, publish=None):
        self.path = path
        self._log = log
        self._publish = publish
        self.records: list[dict] = []
        self.scorecard: dict = {}
        if path is not None and path.exists():  # approval/upload reopen the same run folder
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.records = saved.get("records", [])
                self.scorecard = saved.get("scorecard", {})
            except (OSError, ValueError):
                pass

    def _save(self):
        if self.path is None:
            return
        try:
            self.path.write_text(json.dumps({"records": self.records, "scorecard": self.scorecard},
                                            indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        except OSError:
            pass

    def record(self, stage: str, subject: str, options: list[dict], chosen=None,
               rule: str = "highest points", note: str = "", detail_lines: int = 4) -> dict:
        """Record one decision. ``chosen`` is a name, a list of names, or None (= top option)."""
        ranked = sorted(options, key=lambda o: (o.get("rejected", False), -o["points"]))
        if chosen is None:
            winners = [ranked[0]["name"]] if ranked and not ranked[0].get("rejected") else []
        else:
            winners = [chosen] if isinstance(chosen, str) else list(chosen)
        for opt in ranked:
            opt["status"] = ("chosen" if opt["name"] in winners else
                             "rejected" if opt.get("rejected") else "not chosen")
        best = next((o for o in ranked if o["status"] == "chosen"), None)
        runner = next((o for o in ranked if o["status"] == "not chosen"), None)
        margin = round(best["points"] - runner["points"], 1) if best and runner else None
        rec = {"ts": time.time(), "stage": stage, "subject": subject, "rule": rule,
               "chosen": winners, "margin": margin, "note": note, "options": ranked}
        self.records.append(rec)
        self._save()
        if self._publish:
            self._publish(rec)
        if self._log:
            self._log_record(rec, detail_lines)
        return rec

    def _log_record(self, rec: dict, detail_lines: int):
        opts = rec["options"]
        best = next((o for o in opts if o["status"] == "chosen"), None)
        runner = next((o for o in opts if o["status"] == "not chosen"), None)
        if best and runner:
            head = (f"{best['name']} {best['points']:.1f} beats {runner['name']} "
                    f"{runner['points']:.1f} (+{rec['margin']:.1f})")
        elif best:
            others = sum(1 for o in opts if o["status"] == "rejected")
            head = f"{best['name']} {best['points']:.1f}" + (f" (other options rejected: {others})" if others else
                                                             " (only option)")
        else:
            head = "nothing chosen"
        if len(rec["chosen"]) > 1:
            head = f"{len(rec['chosen'])} chosen: " + ", ".join(rec["chosen"][:4])
        self._log(f"[points] {rec['stage']} · {rec['subject']}: {head} · rule: {rec['rule']}")
        for opt in opts[:detail_lines]:
            mark = {"chosen": "✓", "rejected": "✗", "not chosen": "·"}[opt["status"]]
            why = f" | {opt['why']}" if opt.get("why") else ""
            self._log(f"   {mark} {opt['name']}: {formula(opt)}{why}"[:400])
        if len(opts) > detail_lines:
            self._log(f"   … {len(opts) - detail_lines} more option(s) in decisions.json")
        if rec.get("note"):
            self._log(f"   note: {rec['note']}"[:400])

    def score(self, part: str, points: float, breakdown: list[dict] | None = None, why: str = ""):
        """Set one part of the reel scorecard (topic, research, script, visuals, pacing)."""
        self.scorecard.setdefault("parts", {})[part] = {
            "points": round(max(0.0, min(100.0, float(points))), 1),
            "breakdown": breakdown or [], "why": why}
        self._save()

    def overall(self, weights: dict | None = None) -> dict:
        weights = {**DEFAULT_WEIGHTS, **(weights or {})}
        got = self.scorecard.get("parts", {})
        used = {k: w for k, w in weights.items() if k in got and w > 0}
        total_w = sum(used.values()) or 1
        overall = sum(got[k]["points"] * w for k, w in used.items()) / total_w
        weakest = min(used, key=lambda k: got[k]["points"]) if used else None
        self.scorecard.update({"overall": round(overall, 1), "weights": weights, "weakest": weakest})
        self._save()
        return self.scorecard


def scorecard_lines(card: dict) -> list[str]:
    """Log lines for the reel scorecard: overall = part × weight + ..."""
    parts_ = card.get("parts", {})
    weights = card.get("weights", DEFAULT_WEIGHTS)
    used = [k for k in weights if k in parts_ and weights[k] > 0]
    total_w = sum(weights[k] for k in used) or 1
    terms = " + ".join(f"{k} {parts_[k]['points']:g}×{weights[k] / total_w:.0%}" for k in used)
    lines = [f"[points] reel scorecard: {card.get('overall')}/100 = {terms}"]
    for k in used:
        p = parts_[k]
        detail = "; ".join(f"{b['criterion']} {b['value']:g}" for b in p.get("breakdown", [])[:4])
        lines.append(f"   {k:<8} {p['points']:>5.1f}  {p.get('why', '')}" + (f" [{detail}]" if detail else ""))
    if card.get("weakest"):
        lines.append(f"   weakest part: {card['weakest']} (improve this first)")
    return [line[:400] for line in lines]


def decide(ctx, stage: str, subject: str, options: list[dict], **kw) -> dict | None:
    """Record through ``ctx.decisions`` when the run has one (tests use simpler contexts)."""
    rec_log = getattr(ctx, "decisions", None)
    if rec_log is None:
        tmp = Decisions(log=getattr(ctx, "log", None))
        return tmp.record(stage, subject, options, **kw)
    return rec_log.record(stage, subject, options, **kw)


def score(ctx, part: str, points: float, breakdown=None, why: str = ""):
    rec_log = getattr(ctx, "decisions", None)
    if rec_log is not None:
        rec_log.score(part, points, breakdown, why)

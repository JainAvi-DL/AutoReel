"""Sound director and sound supervisor.

Sound director (``plan_sound``): decides which sound effects play and how loud, before
anything is mixed. Each style pack has a sound style (calm news pages get fewer, softer
effects; Bold Kinetic gets more and louder). It keeps at most N effects in any 10 seconds,
never stacks two effects within 0.3 s, and follows the director's per-scene notes
("less" / "none" / "more"). Every choice is logged with points.

Sound supervisor (``supervise``): measures the mixed track. An effect that is as loud as the
voice while a word is spoken masks it; the supervisor turns such effects down and mixes once
more. After loudness normalisation it checks the target loudness, the true peak, the silence
before the first word and the speaking rate, and reports them as a QA review.

Both are plain signal processing: free, fast and the same every time.
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from . import decisions, library, qa
from . import media as media_lib

# Per style pack: effect volume (x the Settings volume), most effects in any 10 s, and the mood.
STYLES = {
    "neon-data": {"volume": 1.0, "per_10s": 4, "mood": "techy, clean hits"},
    "editorial-light": {"volume": 0.75, "per_10s": 3, "mood": "calm news page"},
    "paper-tutorial": {"volume": 0.8, "per_10s": 3, "mood": "friendly classroom"},
    "bold-kinetic": {"volume": 1.15, "per_10s": 5, "mood": "punchy and fast"},
    "desi-pop": {"volume": 1.0, "per_10s": 4, "mood": "playful"},
}
DEFAULT_STYLE = {"volume": 1.0, "per_10s": 4, "mood": "neutral"}
# Which effects matter most when some must go: the opening boom and the CTA ding stay longest.
PRIORITY = {"boom": 5, "ding": 4, "swish": 3, "whoosh": 3, "pop": 2, "tick": 1}
MIN_GAP = 0.3            # seconds between two effects; closer ones would blur into one
MASK_MARGIN_DB = -6.0    # an effect must stay 6 dB under the voice while a word is spoken
SPEECH_DB = -35.0        # voice RMS above this (dBFS) counts as speaking
NOTE_GAIN = {"none": 0.0, "less": 0.6, "more": 1.3}


def _bursts(events: list[tuple[float, str, float]]) -> list[list[tuple[float, str, float]]]:
    """Group a typing burst (ticks 0.09 s apart) into one unit, so it counts as one effect."""
    groups: list[list] = []
    for ev in sorted(events):
        if groups and ev[1] == "tick" and groups[-1][-1][1] == "tick" and ev[0] - groups[-1][-1][0] < 0.2:
            groups[-1].append(ev)
        else:
            groups.append([ev])
    return groups


def plan_sound(ctx, comp: dict, pack_id: str | None, msettings: dict, notes: dict | None = None) -> dict:
    """Sound director: the effects to mix, with the reasons. ``notes`` = {scene index: none|less|more}."""
    style = STYLES.get(pack_id or "", DEFAULT_STYLE)
    base = max(0.0, min(1.0, float(msettings.get("sfx_volume", 0.35))))
    volume = round(min(1.0, base * style["volume"]), 3)
    notes = notes or {}
    scenes = comp.get("scenes") or []

    def scene_at(t: float) -> int:
        idx = 0
        for sc in scenes:
            if float(sc["start"]) - 0.1 <= t:
                idx = int(sc["i"]) if "i" in sc else scenes.index(sc)
        return idx

    raw = media_lib.sfx_events(comp)
    dropped: list[str] = []
    kept_groups = []
    for group in _bursts(raw):
        t, name = group[0][0], group[0][1]
        gain = NOTE_GAIN.get(notes.get(scene_at(t), ""), 1.0)
        if gain == 0.0:
            dropped.append(f"{name} at {t:.1f}s (director: no effects in scene {scene_at(t)})")
            continue
        kept_groups.append([(et, en, eg * gain) for et, en, eg in group])
    # Never stack: keep the more important of two effects closer than MIN_GAP.
    spaced: list[list] = []
    for group in sorted(kept_groups, key=lambda g: g[0][0]):
        if spaced and group[0][0] - spaced[-1][0][0] < MIN_GAP:
            if PRIORITY.get(group[0][1], 0) > PRIORITY.get(spaced[-1][0][1], 0):
                dropped.append(f"{spaced[-1][0][1]} at {spaced[-1][0][0]:.1f}s (too close to {group[0][1]})")
                spaced[-1] = group
            else:
                dropped.append(f"{group[0][1]} at {group[0][0]:.1f}s (too close to {spaced[-1][0][1]})")
            continue
        spaced.append(group)
    # Density: in any 10 s window keep at most per_10s effects, removing the least important first.
    limit = style["per_10s"]
    changed = True
    while changed:
        changed = False
        for g in spaced:
            window = [x for x in spaced if g[0][0] <= x[0][0] < g[0][0] + 10]
            if len(window) > limit:
                weakest = min(window, key=lambda x: (PRIORITY.get(x[0][1], 0), -x[0][0]))
                spaced.remove(weakest)
                dropped.append(f"{weakest[0][1]} at {weakest[0][0]:.1f}s (more than {limit} effects in 10 s)")
                changed = True
                break
    events = [ev for g in spaced for ev in g]
    decisions.decide(ctx, "audio", "sound plan", [
        decisions.option("pack-tuned effects", 82 if events else 0, rejected=not events,
                         why=(f"{len(spaced)} effects ({', '.join(sorted({e[1] for e in events}))}) at volume "
                              f"{volume:g}; {style['mood']}; max {limit} per 10 s"
                              + (f"; dropped {len(dropped)}" if dropped else ""))[:200]),
        decisions.option("every effect", 60, why=f"{len(_bursts(raw))} effects, no spacing or density rule"),
        decisions.option("voice only", 50, why="cleanest, but no audio cues for cuts and cards")],
        chosen="pack-tuned effects" if events else "voice only",
        rule="sound director: pack sound style, 0.3 s spacing, density limit, director notes",
        note="; ".join(dropped[:4]))
    return {"events": events, "volume": volume, "dropped": dropped, "style": style,
            "pack": pack_id, "notes": notes}


def _read(wav: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(wav)) as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        raise ValueError("only 16-bit WAV is supported")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32).reshape(-1, params.nchannels) / 32768
    return data, params.framerate, params.nchannels


def _db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)) if len(x) else -120.0


def mix(voice_wav: Path, out_wav: Path, plan: dict, duration: float) -> dict:
    """Voice + the planned effects. Returns {placed, masked: [(t, name, sfx dB, voice dB)], peak}."""
    voice, sr, ch = _read(voice_wav)
    total = max(len(voice), int(duration * sr) + sr)
    track = np.zeros(total, dtype=np.float32)
    cache: dict[str, np.ndarray] = {}
    placed, spans = 0, []
    for t, name, gain in plan["events"]:
        path = library.sfx_path(name)
        if path is None:
            continue
        if name not in cache:
            snd = media_lib._load_mono(path)
            if sr != library.SR:
                x = np.linspace(0, len(snd) - 1, int(len(snd) * sr / library.SR))
                snd = np.interp(x, np.arange(len(snd)), snd).astype(np.float32)
            cache[name] = snd
        snd = cache[name] * gain * plan["volume"]
        a = int(t * sr)
        b = min(total, a + len(snd))
        if a >= total or b <= a:
            continue
        track[a:b] += snd[: b - a]
        spans.append((t, name, a, b))
        placed += 1
    mono_voice = np.zeros(total, dtype=np.float32)
    mono_voice[:len(voice)] = voice.mean(axis=1)
    masked = []
    for t, name, a, b in spans:
        v, s = _db(mono_voice[a:b]), _db(track[a:b])
        if v > SPEECH_DB and s > v + MASK_MARGIN_DB:
            masked.append((round(t, 2), name, round(s, 1), round(v, 1)))
    out = np.zeros((total, ch), dtype=np.float32)
    out[:len(voice)] = voice
    out += track[:, None]
    peak = float(np.max(np.abs(out))) or 1.0
    if peak > 0.98:  # never clip: scale down instead
        out *= 0.98 / peak
    with wave.open(str(out_wav), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(out, -1, 1) * 32767).astype(np.int16).tobytes())
    return {"placed": placed, "masked": masked, "peak": round(peak, 3)}


def supervise_mix(ctx, voice_wav: Path, out_wav: Path, plan: dict, duration: float) -> dict:
    """Mix, and if an effect covers a spoken word, turn those effects down and mix once more."""
    stats = mix(voice_wav, out_wav, plan, duration)
    if stats["masked"]:
        loud_times = {m[0] for m in stats["masked"]}
        plan = {**plan, "events": [(t, n, g * 0.45 if round(t, 2) in loud_times else g) for t, n, g in plan["events"]]}
        again = mix(voice_wav, out_wav, plan, duration)
        ctx.log(f"Sound supervisor: {len(stats['masked'])} effect(s) were as loud as the voice "
                f"({', '.join(f'{m[1]} at {m[0]}s' for m in stats['masked'][:3])}); turned them down "
                f"by 7 dB · still masking: {len(again['masked'])}")
        again["fixed"] = len(stats["masked"])
        stats = again
    return {**stats, "plan": plan}


def speech_window(voice_wav: Path) -> tuple[float, float]:
    """(first, last) second where the voice is audible."""
    voice, sr, _ = _read(voice_wav)
    mono = voice.mean(axis=1)
    hop = int(sr * 0.02)
    levels = [_db(mono[k:k + hop]) for k in range(0, len(mono), hop)]
    loud = [k for k, lv in enumerate(levels) if lv > SPEECH_DB - 5]
    if not loud:
        return 0.0, 0.0
    return loud[0] * 0.02, (loud[-1] + 1) * 0.02


def review(ctx, voice_wav: Path, stats: dict, loud: dict | None, target: float, peak_limit: float,
           words: int) -> dict:
    """Sound QA after the mix and loudness pass; also sets the scorecard's 'sound' points."""
    first, last = speech_window(voice_wav)
    speaking = max(0.1, last - first)
    rate = words / speaking
    checks = [
        qa.check("effects never cover a word", not stats.get("masked"),
                 (f"{len(stats['masked'])} still as loud as the voice" if stats.get("masked") else
                  f"{stats.get('placed', 0)} effects, all 6 dB+ under the voice"
                  + (f" (supervisor turned {stats['fixed']} down)" if stats.get("fixed") else "")), weight=1.5),
        qa.check("loudness on target", loud is not None and abs(loud["after"] - target) <= 1.0,
                 f"{loud['after']:.1f} LUFS (target {target:g})" if loud else "not normalised", weight=1.5,
                 points=100 - 40 * abs(loud["after"] - target) if loud else 40),
        qa.check("true peak under the limit", loud is not None and loud["true_peak"] <= peak_limit + 0.3,
                 f"{loud['true_peak']:.1f} dBTP (limit {peak_limit:g})" if loud else "not measured"),
        qa.check("voice starts at once", first <= 0.4, f"first word at {first:.2f}s", weight=0.5),
        qa.check("speaking rate", 1.8 <= rate <= 4.2, f"{rate:.1f} words/s", weight=0.5,
                 points=100 if 1.8 <= rate <= 4.2 else 50),
        qa.check("effects in budget", len(stats.get("plan", {}).get("dropped", [])) <= 6,
                 f"{stats.get('placed', 0)} placed, {len(stats.get('plan', {}).get('dropped', []))} dropped "
                 "by the sound director", weight=0.25),
    ]
    rep = qa.review(ctx, "sound", checks)
    breakdown = [{"criterion": c["name"], "value": c["points"], "weight": c["weight"],
                  "points": round(c["points"] * c["weight"], 1)} for c in checks]
    decisions.score(ctx, "sound", rep["points"], breakdown,
                    f"{rep['passed']}/{rep['total']} sound checks passed"
                    + (f"; failed: {'; '.join(rep['failed'])[:120]}" if rep["failed"] else ""))
    return rep

"""SQLite storage: runs, stage status, logs, reels and their performance history."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from .config import DATA

DB_PATH = DATA / "reelforge.db"
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started REAL, finished REAL,
    status TEXT,              -- running | awaiting_approval | ready_for_upload | published | failed | rejected
    trigger TEXT,             -- manual | scheduler
    current_stage TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS stages (
    run_id INTEGER, stage TEXT,
    status TEXT,              -- pending | running | done | failed | skipped
    started REAL, finished REAL,
    output TEXT,              -- JSON
    PRIMARY KEY (run_id, stage)
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER, ts REAL, level TEXT, stage TEXT, msg TEXT
);
CREATE TABLE IF NOT EXISTS reels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER, created REAL,
    topic TEXT, category TEXT, hook TEXT, hook_style TEXT,
    script TEXT, title TEXT, caption TEXT, hashtags TEXT,
    duration REAL, video_path TEXT, thumb_path TEXT,
    critic_score REAL, predicted_views TEXT,
    status TEXT,              -- awaiting_approval | ready_for_upload | uploading | published | rejected | failed
    published_at REAL, post_url TEXT,
    views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER,
    metrics_updated REAL,
    flags TEXT,               -- JSON list of quality warnings shown in the Approval queue
    score REAL,               -- overall reel points (0-100) from the scorecard
    scorecard TEXT            -- JSON: points per part (topic, research, script, visuals, pacing)
);
CREATE TABLE IF NOT EXISTS trends (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER, ts REAL, source TEXT, title TEXT, score REAL, url TEXT
);
"""


@contextmanager
def conn():
    with _lock:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(stages)").fetchall()}
        if "steps" not in cols:
            c.execute("ALTER TABLE stages ADD COLUMN steps TEXT")
        reel_cols = {r["name"] for r in c.execute("PRAGMA table_info(reels)").fetchall()}
        for col, kind in (("flags", "TEXT"), ("score", "REAL"), ("scorecard", "TEXT")):
            if col not in reel_cols:
                c.execute(f"ALTER TABLE reels ADD COLUMN {col} {kind}")
        # A crash/restart leaves "running" rows behind; mark them so the UI is honest.
        c.execute("UPDATE runs SET status='failed', error='interrupted (server restarted)' WHERE status='running'")
        c.execute("UPDATE stages SET status='failed' WHERE status='running'")
        c.execute("UPDATE reels SET status='failed' WHERE status='uploading'")


def q(sql: str, args=()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def q1(sql: str, args=()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def exec_(sql: str, args=()) -> int:
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def insert(table: str, **fields) -> int:
    cols = ",".join(fields)
    marks = ",".join("?" * len(fields))
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    return exec_(f"INSERT INTO {table} ({cols}) VALUES ({marks})", vals)


def update(table: str, where: dict, **fields):
    sets = ",".join(f"{k}=?" for k in fields)
    conds = " AND ".join(f"{k}=?" for k in where)
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    exec_(f"UPDATE {table} SET {sets} WHERE {conds}", vals + list(where.values()))


def now() -> float:
    return time.time()

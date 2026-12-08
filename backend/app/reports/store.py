"""Saved custom metrics and saved reports (SQLite, per user, private).

A custom metric stores the SQL of the user's OWN confirmed chat answer (taken
from the query log on the server, never from the browser) plus the meaning
they confirmed. A saved report stores only its spec (title, period, state and
the list of blocks); numbers are always recomputed.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from app.config import BACKEND_DIR

DB_PATH: Path = BACKEND_DIR / "reports.sqlite"
_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS custom_metrics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    name        TEXT NOT NULL,
    description TEXT,
    question    TEXT,
    sql         TEXT NOT NULL,
    period      TEXT,      -- JSON {start, end, label} the metric was built for, or null (all data)
    place       TEXT,      -- where it was built for, e.g. "Bihar" or "All India"
    shape       TEXT NOT NULL,
    unit        TEXT NOT NULL,
    measure     TEXT,
    label_col   TEXT,
    value_col   TEXT,
    redatable   INTEGER NOT NULL DEFAULT 0,
    additive    INTEGER NOT NULL DEFAULT 0,   -- values add up (a plain SUM/COUNT): totals and shares allowed
    created     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS saved_reports (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  TEXT NOT NULL,
    title    TEXT NOT NULL,
    spec     TEXT NOT NULL,
    updated  REAL NOT NULL
);
"""


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=5)  # DB_PATH read at call time (tests point it elsewhere)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    return c


# ---- custom metrics -----------------------------------------------------------------------
def add_metric(user: str, rec: dict) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO custom_metrics (user_id, name, description, question, sql, period, place, shape, unit, "
            "measure, label_col, value_col, redatable, additive, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user, rec["name"], rec.get("description"), rec.get("question"), rec["sql"],
             json.dumps(rec.get("period")) if rec.get("period") else None, rec.get("place"), rec["shape"],
             rec["unit"], rec.get("measure"), rec.get("label_col"), rec.get("value_col"),
             1 if rec.get("redatable") else 0, 1 if rec.get("additive") else 0, time.time()))
        return int(cur.lastrowid)


def _metric(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["period"] = json.loads(d["period"]) if d.get("period") else None
    d["redatable"] = bool(d["redatable"])
    d["additive"] = bool(d["additive"])
    return d


def list_metrics(user: str) -> list[dict]:
    with _lock, _conn() as c:
        return [_metric(r) for r in c.execute(
            "SELECT * FROM custom_metrics WHERE user_id = ? ORDER BY created DESC", (user,)).fetchall()]


def get_metric(user: str, metric_id: int) -> dict | None:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM custom_metrics WHERE id = ? AND user_id = ?", (metric_id, user)).fetchone()
    return _metric(r) if r else None


def delete_metric(user: str, metric_id: int) -> bool:
    with _lock, _conn() as c:
        return c.execute("DELETE FROM custom_metrics WHERE id = ? AND user_id = ?", (metric_id, user)).rowcount > 0


# ---- saved reports ------------------------------------------------------------------------
def save_report(user: str, title: str, spec: dict, report_id: int | None = None) -> int:
    now = time.time()
    with _lock, _conn() as c:
        if report_id is not None:
            n = c.execute("UPDATE saved_reports SET title = ?, spec = ?, updated = ? WHERE id = ? AND user_id = ?",
                          (title, json.dumps(spec), now, report_id, user)).rowcount
            if n:
                return report_id
        cur = c.execute("INSERT INTO saved_reports (user_id, title, spec, updated) VALUES (?,?,?,?)",
                        (user, title, json.dumps(spec), now))
        return int(cur.lastrowid)


def list_reports(user: str) -> list[dict]:
    with _lock, _conn() as c:
        return [{"id": r["id"], "title": r["title"], "updated": r["updated"]} for r in c.execute(
            "SELECT id, title, updated FROM saved_reports WHERE user_id = ? ORDER BY updated DESC", (user,)).fetchall()]


def get_report(user: str, report_id: int) -> dict | None:
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM saved_reports WHERE id = ? AND user_id = ?", (report_id, user)).fetchone()
    return {"id": r["id"], "title": r["title"], "spec": json.loads(r["spec"]), "updated": r["updated"]} if r else None


def delete_report(user: str, report_id: int) -> bool:
    with _lock, _conn() as c:
        return c.execute("DELETE FROM saved_reports WHERE id = ? AND user_id = ?", (report_id, user)).rowcount > 0

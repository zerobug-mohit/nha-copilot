"""Query logging (§5).

Stored in a local SQLite file because the BigQuery service account is read-only.
Every turn (success, rejection, or error) is logged; failed queries are the
primary input for improving GOVERNANCE.md.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from app.config import BACKEND_DIR

DB_PATH = BACKEND_DIR / "query_log.sqlite"
_lock = Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_log (
    query_id           TEXT PRIMARY KEY,
    session_id         TEXT,
    user_id            TEXT,
    user_role          TEXT,
    timestamp          TEXT,
    original_question  TEXT,
    resolved_geography TEXT,
    resolved_period    TEXT,
    generated_sql      TEXT,
    execution_status   TEXT,
    error_message      TEXT,
    row_count          INTEGER,
    response_shown     TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    feedback_id  TEXT PRIMARY KEY,
    query_id     TEXT,
    user_id      TEXT,
    user_role    TEXT,
    timestamp    TEXT,
    rating       TEXT,      -- up | down
    reason       TEXT,
    UNIQUE (query_id, user_id)
);
"""


def init_db() -> None:
    with _lock, sqlite3.connect(DB_PATH) as conn:
        conn.executescript(_SCHEMA)
        conn.commit()


def log_query(
    *,
    session_id: str,
    user_id: str,
    user_role: str,
    original_question: str,
    resolved_geography: Any,
    resolved_period: Any,
    generated_sql: str | None,
    execution_status: str,
    error_message: str | None,
    row_count: int | None,
    response_shown: str | None,
) -> str:
    query_id = str(uuid.uuid4())
    row = (
        query_id,
        session_id,
        user_id,
        user_role,
        datetime.now(timezone.utc).isoformat(),
        original_question,
        json.dumps(resolved_geography, default=str),
        json.dumps(resolved_period, default=str),
        generated_sql,
        execution_status,
        error_message,
        row_count,
        response_shown,
    )
    with _lock, sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO query_log VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", row
        )
        conn.commit()
    return query_id


def fetch_logs(limit: int = 200) -> list[dict]:
    with _lock, sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT * FROM query_log ORDER BY timestamp DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in cur.fetchall()]


def save_feedback(*, query_id: str, user_id: str, user_role: str, rating: str, reason: str | None) -> bool:
    """A user's 👍/👎 on one of THEIR answers (latest vote wins). False when the
    answer is not theirs or does not exist."""
    with _lock, sqlite3.connect(DB_PATH) as conn:
        owner = conn.execute("SELECT user_id FROM query_log WHERE query_id = ?", (query_id,)).fetchone()
        if not owner or owner[0] != user_id:
            return False
        conn.execute(
            "INSERT INTO feedback VALUES (?,?,?,?,?,?,?) ON CONFLICT(query_id, user_id) DO UPDATE SET "
            "rating = excluded.rating, reason = excluded.reason, timestamp = excluded.timestamp",
            (str(uuid.uuid4()), query_id, user_id, user_role, datetime.now(timezone.utc).isoformat(),
             rating, reason),
        )
        conn.commit()
    return True


def fetch_feedback(limit: int = 200) -> list[dict]:
    """Feedback joined with the question and answer it is about (admin view)."""
    with _lock, sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT f.timestamp, f.user_id, f.user_role, f.rating, f.reason, q.original_question, "
            "q.response_shown, q.generated_sql, q.query_id FROM feedback f "
            "LEFT JOIN query_log q ON q.query_id = f.query_id ORDER BY f.timestamp DESC LIMIT ?", (limit,))
        return [dict(r) for r in cur.fetchall()]

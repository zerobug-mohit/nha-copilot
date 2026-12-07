"""Reuse model replies for repeated questions (LLM_CACHE).

Officials ask the same things often ("ABHA in Bihar this month"). Every step's
model call is deterministic in its inputs — the prompt carries the question,
the user's answers, the role, the resolved dates and the data facts — so a
reply can be reused when, and only when, EVERYTHING the model would see is the
same:

  key = sha256(model, server URL, temperature, the step's thinking settings,
               system prompt, user prompt, output schema, data-profile build)

What is cached is the model's reply, never the answer: the SQL checks, the
query on BigQuery and the analysis of its rows always run live, so the numbers
are always current.

Rules that keep it safe:
  * replies are written only when the turn ENDS WITH AN ANSWER — a turn that
    failed leaves nothing behind, so the next attempt starts fresh;
  * a question asked again in the same session (often a sign of doubt about
    the first answer) bypasses the cache and gets fresh model replies;
  * the data-profile build time is part of the key, so a data refresh
    (profile rebuild, default every 24 h) starts a new cache; entries also
    expire after LLM_CACHE_TTL_HOURS;
  * only turns of the chat graph use it (a scope is set by builder.stream_turn
    / the work-ahead thread); evals and every other caller go straight to the
    model.
"""
from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.nl_to_sql.client import LLMClient, _STEP

logger = logging.getLogger(__name__)


class TurnScope:
    """Replies produced during one turn (across its pauses), written on success."""

    def __init__(self, bypass: bool = False):
        self.bypass = bypass
        self.pending: dict[str, dict] = {}
        self.lock = threading.Lock()


_SCOPE: contextvars.ContextVar[TurnScope | None] = contextvars.ContextVar("llm_cache_scope", default=None)
_scopes: dict[str, TurnScope] = {}
_scopes_lock = threading.Lock()
_db_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# turn scopes
# --------------------------------------------------------------------------- #
def new_turn(thread_id: str, bypass: bool = False) -> TurnScope:
    with _scopes_lock:
        scope = TurnScope(bypass=bypass)
        _scopes[thread_id] = scope
        return scope


def scope_for(thread_id: str) -> TurnScope | None:
    with _scopes_lock:
        return _scopes.get(thread_id)


def attach(thread_id: str | None) -> contextvars.Token | None:
    """Use this thread's turn scope in the current context (the work-ahead thread)."""
    scope = scope_for(thread_id) if thread_id else None
    return _SCOPE.set(scope) if scope is not None else None


def activate(scope: TurnScope | None) -> contextvars.Token:
    return _SCOPE.set(scope)


def deactivate(token: contextvars.Token) -> None:
    _SCOPE.reset(token)


def finish_turn(thread_id: str, answered: bool) -> None:
    """Turn over: write its replies if it ended with an answer, else forget them."""
    with _scopes_lock:
        scope = _scopes.pop(thread_id, None)
    if scope is None or not answered or not scope.pending:
        return
    _put_many(scope.pending)


# --------------------------------------------------------------------------- #
# the client wrapper
# --------------------------------------------------------------------------- #
class CachedLLM(LLMClient):
    def __init__(self, inner: LLMClient):
        self.inner = inner

    def __getattr__(self, name: str) -> Any:  # model, settings, … of the real client
        return getattr(self.inner, name)

    def generate_json(self, system_prompt: str, user_prompt: str, schema: dict | None = None,
                      schema_name: str = "response") -> dict:
        scope = _SCOPE.get()
        if scope is None or not get_settings().llm_cache:
            return self.inner.generate_json(system_prompt, user_prompt, schema=schema, schema_name=schema_name)
        key = _key(self.inner, system_prompt, user_prompt, schema, schema_name)
        if not scope.bypass:
            hit = _get(key)
            if hit is not None:
                logger.info("llm cache hit (%s)", schema_name)
                with scope.lock:
                    scope.pending[key] = hit  # keep it fresh if this turn succeeds too
                return copy.deepcopy(hit)
        out = self.inner.generate_json(system_prompt, user_prompt, schema=schema, schema_name=schema_name)
        if isinstance(out, dict):
            with scope.lock:
                scope.pending[key] = copy.deepcopy(out)
        return out


def wrap(client: LLMClient) -> LLMClient:
    return client if isinstance(client, CachedLLM) else CachedLLM(client)


def _key(inner: LLMClient, system_prompt: str, user_prompt: str, schema: dict | None, schema_name: str) -> str:
    from app.semantic import profile as P

    s = get_settings()
    try:
        prof = P.get_profile()
        stamp = f"{prof.get('dataset')}@{prof.get('built_at')}"
    except Exception:  # noqa: BLE001
        stamp = "no-profile"
    parts = [
        type(inner).__name__, getattr(inner, "model", ""), getattr(inner, "_base_url", ""),
        s.llm_temperature, s.llm_reasoning_effort, _STEP.get(), s.llm_thinking_steps, s.llm_thinking_body,
        stamp, schema_name, schema, system_prompt, user_prompt,
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# storage (SQLite next to the other backend state)
# --------------------------------------------------------------------------- #
def _path() -> Path:
    s = get_settings()
    return Path(s._resolve(s.llm_cache_path))


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_path(), timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS replies (key TEXT PRIMARY KEY, value TEXT NOT NULL, created REAL NOT NULL)")
    return conn


def _get(key: str) -> dict | None:
    ttl = get_settings().llm_cache_ttl_hours * 3600
    try:
        with _db_lock, _conn() as conn:
            row = conn.execute("SELECT value, created FROM replies WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("llm cache read failed: %s", exc)
        return None
    if not row or time.time() - row[1] > ttl:
        return None
    try:
        val = json.loads(row[0])
    except ValueError:
        return None
    return val if isinstance(val, dict) else None


def _put_many(items: dict[str, dict]) -> None:
    now = time.time()
    ttl = get_settings().llm_cache_ttl_hours * 3600
    try:
        with _db_lock, _conn() as conn:
            conn.executemany("INSERT OR REPLACE INTO replies (key, value, created) VALUES (?, ?, ?)",
                             [(k, json.dumps(v, default=str), now) for k, v in items.items()])
            conn.execute("DELETE FROM replies WHERE created < ?", (now - ttl,))
    except sqlite3.Error as exc:
        logger.warning("llm cache write failed: %s", exc)


def clear() -> None:
    try:
        with _db_lock, _conn() as conn:
            conn.execute("DELETE FROM replies")
    except sqlite3.Error as exc:
        logger.warning("llm cache clear failed: %s", exc)

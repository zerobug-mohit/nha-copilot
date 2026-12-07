"""State carried through the LangGraph chat pipeline.

One graph thread == one chat session. `history` and `session_context` persist
across turns (saved by the checkpointer); every other key is per-turn and is
reset by TURN_DEFAULTS when a new question starts.
"""
from __future__ import annotations

from typing import Any, TypedDict


class GraphState(TypedDict, total=False):
    # ---- persistent across turns (per session/thread) ----
    history: list[dict[str, Any]]  # [{role: user|assistant, content}]
    session_context: dict[str, Any]  # confirmed geography / period

    # ---- per-turn input ----
    question: str
    role: str
    username: str
    session_id: str
    mode: str  # "interactive" (chat UI) | "auto" (no pauses, e.g. Explorer)
    today: str | None  # ISO date override (tests)

    # ---- understanding & clarification ----
    resolved: dict[str, Any]  # geography/period from the semantic layer
    failures: list[dict[str, Any]]  # this turn's rejected queries: [{sql, error}]
    late_rounds: int  # questions asked AFTER confirmation (plan doubt, rescue)
    clarify_stage: str  # "early" (before confirm → re-ground) | "late" (→ re-plan)
    guard: str | None  # guardrail rule that blocked the message (app/guardrails.py), else None
    list_cap: int | None  # rows a list query was capped to (guardrail G3), else None
    page: dict[str, Any] | None  # paging info for a list cut at the cap ("Next 100 rows")
    intent: str  # data | chat | out_of_scope
    message: str
    examples: list[str]
    interpretation: dict[str, Any]
    ambiguities: list[dict[str, Any]]
    clarifications: list[dict[str, str]]  # [{question, answer}]
    clarify_rounds: int
    grounding: dict[str, Any]  # phrases mapped to verified real values (filters/notes)
    confirmed: bool

    # ---- planning & SQL ----
    plan: dict[str, Any]
    sql: str
    answer_template: str
    chart_hint: dict[str, Any] | None
    attempts: int
    sql_error: str | None
    error_kind: str | None  # repairable | fatal | rbac | empty
    empty_sql: str | None  # SQL that returned 0 rows (asked to re-check once)
    diagnosis: list[str]  # which WHERE conditions matched nothing (empty results)
    empty_doubt: bool  # an empty answer where nothing passed a threshold (rescue checks the reading)
    caveats: list[str]  # data-coverage notes added to the answer (e.g. a lossy join)

    # ---- results ----
    columns: list[str]
    rows: list[dict[str, Any]]
    result: dict[str, Any]  # final payload sent to the UI


TURN_DEFAULTS: dict[str, Any] = {
    "guard": None,
    "list_cap": None,
    "page": None,
    "failures": [],
    "late_rounds": 0,
    "clarify_stage": "early",
    "resolved": {},
    "intent": "",
    "message": "",
    "examples": [],
    "interpretation": {},
    "ambiguities": [],
    "clarifications": [],
    "clarify_rounds": 0,
    "grounding": {},
    "confirmed": False,
    "plan": {},
    "sql": "",
    "answer_template": "",
    "chart_hint": None,
    "attempts": 0,
    "sql_error": None,
    "error_kind": None,
    "empty_sql": None,
    "diagnosis": [],
    "empty_doubt": False,
    "caveats": [],
    "columns": [],
    "rows": [],
    "result": {},
}

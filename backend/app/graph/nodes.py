"""The steps (nodes) of the LangGraph chat pipeline.

Each node does ONE job, emits progress events for the UI via the stream writer,
and returns a partial state update. LLM steps are small and single-purpose;
geography/time resolution, SQL safety, RBAC and execution stay deterministic.

Nodes that pause for the user (ask_clarify, confirm) do NO work before calling
interrupt(): LangGraph re-runs a paused node from its first line when resumed.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import json
import logging
import re
from typing import Any

from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from app.config import get_settings
from app.db.bigquery_client import get_bigquery_client
from app.graph import grounding as grounding_mod
from app.graph import prompts
from app.graph import sql_verify
from app.graph.governance import TABLE_BLURBS, TABLE_SECTIONS
from app.graph.sql_lint import lint_sql
from app.graph.state import GraphState
from app.nl_to_sql.client import get_llm_client
from app.nl_to_sql.pipeline import (
    FAILURE_MESSAGE,
    _build_chips,
    _format_answer,
    _sanitize_chart,
    analyze_results,
    resolve_entities,
)
from app.nl_to_sql.prompt_builder import _is_devanagari
from app.sql_safety.rbac_filter import check_rbac
from app.sql_safety.validator import validate_sql

logger = logging.getLogger(__name__)

ROLE_ACCESS = (
    "viewer = national/state aggregates only; analyst = + district level; "
    "senior_analyst = + individual facility detail; admin = everything."
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def emit(step: str, label: str, status: str, detail: str | None = None,
         items: list[str] | None = None) -> None:
    """Send one progress event to the UI (no-op when not streaming)."""
    try:
        writer = get_stream_writer()
    except Exception:  # noqa: BLE001 - outside a streaming run
        return
    event: dict[str, Any] = {"type": "step", "id": step, "label": label, "status": status}
    if detail:
        event["detail"] = detail
    if items:
        event["items"] = items
    writer(event)


def _jsonable(obj):
    if isinstance(obj, list):
        return [_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (_dt.date, _dt.datetime)):
        return obj.isoformat()
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    return obj


def _today(state: GraphState) -> _dt.date | None:
    t = state.get("today")
    return _dt.date.fromisoformat(t) if t else None


def _lang_note(question: str) -> str:
    if _is_devanagari(question):
        return ("LANGUAGE (STRICT): the question is in DEVANAGARI — write every human-facing "
                "text in Hindi, Devanagari script. SQL stays ASCII.")
    return ("LANGUAGE: the question is in Latin script — reply in English (or Hinglish in "
            "Latin script if the question is romanised Hindi). No Devanagari.")


def _history_block(history: list[dict] | None) -> str:
    if not history:
        return ""
    lines = []
    for h in history[-8:]:  # last 4 Q&A turns
        tag = "User" if h.get("role") == "user" else "Assistant"
        content = str(h.get("content") or "").strip()
        if content:
            lines.append(f"{tag}: {content[:300]}")
    return "CONVERSATION SO FAR (context only):\n" + "\n".join(lines) if lines else ""


def _clarifications_block(cl: list[dict] | None) -> str:
    if not cl:
        return ""
    return "CLARIFICATIONS SO FAR (the user's own answers — treat as authoritative):\n" + "\n".join(
        f"- {c.get('question')}: {c.get('answer')}" for c in cl
    )


def _merge_resolved(question: str, extra_text: str, today) -> dict:
    """Resolve geography/period from the question AND the user's clarification
    answers. Answers win (they are more recent); ambiguity flags are dropped
    because the user has now been asked."""
    base = resolve_entities(question, today=today)
    if not extra_text.strip():
        return base
    extra = resolve_entities(extra_text, today=today)
    geo = extra["geography"] + [g for g in base["geography"] if g not in extra["geography"]]
    return {
        "geography": geo,
        "ambiguous_geography": [],
        "uncertain_geography": extra.get("uncertain_geography") or base.get("uncertain_geography") or [],
        "period": extra["period"] or base["period"],
    }


_VAGUE_TIME_RE = re.compile(
    r"\b(recent|recently|latest|lately|current|currently|now|trend|over time|growth|"
    r"abhi|haal|hal hi)\b|हाल|अभी|वर्तमान|ताज़ा|ताजा|रुझान",
    re.IGNORECASE,
)


# Recognises a clarifying question that is really "which period?", however the
# model labelled it.
_PERIOD_QUESTION_RE = re.compile(
    r"time ?frame|time period|\bperiod\b|date range|\bwhen\b|which (month|year|quarter|dates?)|"
    r"kab|अवधि|समय|कब|किस (महीने|साल|वर्ष)",
    re.IGNORECASE,
)


def _confirm_needed(state: GraphState) -> bool:
    if state.get("mode") != "interactive":
        return False
    policy = (get_settings().clarify_confirm or "always").lower()
    if policy == "never":
        return False
    if policy == "when_clarified":
        return bool(state.get("clarifications"))
    return True


# --------------------------------------------------------------------------- #
# nodes
# --------------------------------------------------------------------------- #
def resolve(state: GraphState) -> dict:
    """Deterministic geography/period resolution (semantic layer)."""
    return {"resolved": resolve_entities(state["question"], today=_today(state))}


def understand(state: GraphState) -> dict:
    question = state["question"]
    rounds = state.get("clarify_rounds", 0)
    emit("understand", "Understanding your question" if rounds == 0 else
         "Updating my understanding with your answers", "running")

    resolved = state.get("resolved") or {}
    parts = [
        _history_block(state.get("history")),
        f"USER QUESTION:\n{question}",
        _clarifications_block(state.get("clarifications")),
        "RESOLVED ENTITIES (already parsed for you):\n" + json.dumps(resolved, default=str),
        grounding_mod.understand_block(state.get("grounding")),
        f"TODAY: {(_today(state) or _dt.date.today()).isoformat()}",
        f"CALLER ROLE: {state.get('role')} ({ROLE_ACCESS})",
        _lang_note(question),
    ]
    user = "\n\n".join(p for p in parts if p)
    try:
        out = get_llm_client().generate_json(
            prompts.understand_system(), user, schema=prompts.UNDERSTAND_SCHEMA,
            schema_name="understanding",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("understand step failed")
        emit("understand", "Understanding your question", "error")
        return {"intent": "error", "sql_error": str(exc), "error_kind": "fatal"}

    # Verify the interpretation against the data once: a metric on a table that
    # cannot hold a grounded value is re-read with that fact.
    first = out.get("interpretation") if isinstance(out.get("interpretation"), dict) else {}
    conflict = grounding_mod.interpretation_conflict(str(first.get("metric") or ""), state.get("grounding"),
                                                    _KEYWORDS, TABLE_BLURBS)
    if conflict and str(out.get("intent") or "data").lower() == "data":
        logger.info("interpretation conflicts with the data: %s", conflict)
        try:
            out2 = get_llm_client().generate_json(
                prompts.understand_system(), user + "\n\n" + conflict, schema=prompts.UNDERSTAND_SCHEMA,
                schema_name="understanding")
            i2 = out2.get("interpretation") if isinstance(out2.get("interpretation"), dict) else {}
            if not grounding_mod.interpretation_conflict(str(i2.get("metric") or ""), state.get("grounding"),
                                                         _KEYWORDS, TABLE_BLURBS):
                out = out2
            else:
                logger.info("second understanding still conflicts: %s", i2.get("metric"))
        except Exception:  # noqa: BLE001
            logger.warning("second understanding failed", exc_info=True)

    intent = str(out.get("intent") or "data").lower()
    if intent not in ("data", "chat", "out_of_scope"):
        intent = "data"
    interp = out.get("interpretation") if isinstance(out.get("interpretation"), dict) else {}
    interp = {k: str(v).strip() for k, v in interp.items() if str(v or "").strip()}

    ambiguities: list[dict] = []
    for a in out.get("ambiguities") or []:
        if not isinstance(a, dict) or not str(a.get("question") or "").strip():
            continue
        opts = [str(o).strip() for o in (a.get("options") or []) if str(o).strip()][:5]
        ambiguities.append({"question": str(a["question"]).strip(), "options": opts,
                            "dimension": str(a.get("dimension") or "other")})
    # Data-derived backstop: a count over a table whose rows repeat an entity
    # (link rows vs distinct facilities) is asked unless the user said which.
    gq = None
    if intent == "data" and rounds == 0:
        try:
            gq = grounding_mod.grain_question(_guess_tables(state)[0], question)
        except Exception:  # noqa: BLE001
            gq = None
    # Drop model-written questions that the question or the data already settle.
    if intent == "data":
        kept = []
        for a in ambiguities:
            why = grounding_mod.settled(a, question, state.get("grounding"), gq is not None)
            if why:
                logger.info("dropped settled question %r: %s", a["question"], why)
            else:
                kept.append(a)
        ambiguities = kept
    if gq and not any(a["dimension"] == "metric" for a in ambiguities):
        ambiguities.insert(0, gq)
    # Backstop: a new question that names nothing measurable ("show me the usage
    # in Bihar") must ask which measure — when no table is identifiable from its
    # words and nothing in it was matched to a stored value.
    if (intent == "data" and rounds == 0 and not state.get("history")
            and not any(a["dimension"] == "metric" for a in ambiguities)
            and not grounding_mod.MEASURABLE_RE.search(question)
            and not any(f.get("kind") in ("value", "name")
                        for f in (state.get("grounding") or {}).get("filters") or [])):
        ambiguities.insert(0, {"question": "Which measure should I use?", "options": list(_MEASURE_OPTIONS),
                               "dimension": "metric"})
    # Deterministic backstop: an ambiguous place name is always asked (first round).
    if resolved.get("ambiguous_geography") and rounds == 0:
        alts = sorted({f"{g['name']}, {g['state_name']}" for g in resolved.get("geography", [])
                       if g.get("name") and g.get("state_name")})
        if not any(a["dimension"] == "geography" for a in ambiguities):
            ambiguities.insert(0, {"question": resolved["ambiguous_geography"][0],
                                   "options": alts, "dimension": "geography"})
    # Small models sometimes ask "which period?" anyway; a missing period has a
    # default (full data window), so drop that question unless the user used a
    # vague time word the resolver couldn't pin down ("recently", "latest"…).
    if not resolved.get("period") and not _VAGUE_TIME_RE.search(question):
        ambiguities = [a for a in ambiguities
                       if a["dimension"].lower() not in ("period", "time", "date")
                       and not _PERIOD_QUESTION_RE.search(a["question"])]
    grounding = state.get("grounding") or {}
    if intent == "data":
        try:
            grounding = grounding_mod.complete_places(grounding, interp, resolved, get_llm_client())
        except Exception:  # noqa: BLE001
            logger.warning("place completeness check failed", exc_info=True)
        # Evidence-based questions (from the data itself) come first.
        if rounds < get_settings().clarify_max_rounds:
            asked = {a["question"] for a in ambiguities}
            ambiguities = [a for a in grounding.get("ambiguities") or [] if a["question"] not in asked] + ambiguities
        labels = [f["label"] for f in grounding.get("filters") or []]
        if labels:
            interp["mappings"] = "; ".join(labels)
        if grounding.get("notes"):
            interp["notes"] = " ".join(grounding["notes"])
    ambiguities = ambiguities[:3]

    detail = interp.get("restatement") if intent == "data" else None
    emit("understand", "Understood your question" if not ambiguities else
         "A few details need clarifying", "done", detail=detail)
    message = re.sub(r"^\s*(out_of_scope|chat|data|message)\s*:\s*", "", str(out.get("message") or ""),
                     flags=re.IGNORECASE).strip()
    return {
        "intent": intent,
        "message": message,
        "examples": [str(e).strip() for e in (out.get("examples") or []) if str(e).strip()][:3],
        "interpretation": interp,
        "ambiguities": ambiguities,
        "grounding": grounding,
    }


def ground(state: GraphState) -> dict:
    """Know the data first: map the question's restricting phrases to verified
    real values (grounding.py) BEFORE the understand step interprets it."""
    emit("ground", "Matching your words to the data", "running")
    clar_text = "\n".join(f"{c.get('question')}: {c.get('answer')}" for c in state.get("clarifications") or [])
    try:
        g = grounding_mod.ground(state["question"], clar_text, state.get("resolved") or {}, get_llm_client())
    except Exception:  # noqa: BLE001 - grounding is an aid, never fatal
        logger.warning("grounding failed", exc_info=True)
        g = {"filters": [], "ambiguities": [], "notes": []}
    labels = [f["label"] for f in g.get("filters") or []]
    emit("ground", "Matched your words to the data" if labels else "Checked your words against the data",
         "done", items=labels + list(g.get("notes") or []) or None)
    return {"grounding": {k: g.get(k) or ([] if k != "candidates" else {})
                          for k in ("filters", "ambiguities", "notes", "candidates")}}


def ask_clarify(state: GraphState) -> dict:
    """PAUSE: show the clarifying questions; resume with the user's answers.

    Resume value: {"answers": [{"question", "answer"}], "note": "free text"}
    (a plain string is accepted as a free-text answer)."""
    reply = interrupt({
        "type": "clarify",
        "message": state.get("message") or "",
        "questions": [{"question": a["question"], "options": a["options"]}
                      for a in state.get("ambiguities") or []],
        "interpretation": state.get("interpretation") or {},
    })
    new: list[dict] = []
    if isinstance(reply, str):
        new.append({"question": "User's answer", "answer": reply})
    elif isinstance(reply, dict):
        for a in reply.get("answers") or []:
            if isinstance(a, dict) and str(a.get("answer") or "").strip():
                new.append({"question": str(a.get("question") or ""), "answer": str(a["answer"]).strip()})
        if str(reply.get("note") or "").strip():
            new.append({"question": "Additional detail", "answer": str(reply["note"]).strip()})
    clar = (state.get("clarifications") or []) + new
    emit("clarify", "Got your answers", "done")
    answers_text = " ".join(c["answer"] for c in clar)
    return {
        "clarifications": clar,
        "clarify_rounds": state.get("clarify_rounds", 0) + 1,
        "ambiguities": [],
        "resolved": _merge_resolved(state["question"], answers_text, _today(state)),
    }


def confirm(state: GraphState) -> dict:
    """PAUSE: "Here's what I understood — correct?"

    Resume value: {"confirmed": true} or {"confirmed": false, "correction": "..."}."""
    reply = interrupt({
        "type": "confirm",
        "interpretation": state.get("interpretation") or {},
        "restatement": (state.get("interpretation") or {}).get("restatement", ""),
    })
    ok = bool(reply.get("confirmed")) if isinstance(reply, dict) else str(reply).strip().lower() in (
        "yes", "y", "ok", "haan", "ha", "हाँ", "हां", "correct")
    if ok:
        emit("confirm", "You confirmed the request", "done")
        return {"confirmed": True}
    correction = ""
    if isinstance(reply, dict):
        correction = str(reply.get("correction") or "").strip()
    elif isinstance(reply, str):
        correction = reply.strip()
    clar = list(state.get("clarifications") or [])
    if correction:
        clar.append({"question": "Correction to my understanding", "answer": correction})
    emit("confirm", "Revising based on your correction", "done")
    answers_text = " ".join(c["answer"] for c in clar)
    return {
        "confirmed": False,
        "clarifications": clar,
        "resolved": _merge_resolved(state["question"], answers_text, _today(state)),
    }


def plan(state: GraphState) -> dict:
    emit("plan", "Planning the analysis", "running")
    question = state["question"]
    user = "\n\n".join(p for p in [
        f"USER QUESTION:\n{question}",
        "CONFIRMED REQUEST:\n" + json.dumps(state.get("interpretation") or {}, ensure_ascii=False),
        _clarifications_block(state.get("clarifications")),
        "RESOLVED ENTITIES:\n" + json.dumps(state.get("resolved") or {}, default=str),
        grounding_mod.filters_block(state.get("grounding")),
        _lang_note(question),
    ] if p)
    try:
        out = get_llm_client().generate_json(prompts.plan_system(), user,
                                             schema=prompts.PLAN_SCHEMA, schema_name="plan")
    except Exception:  # noqa: BLE001 - a failed plan isn't fatal; SQL step can still try
        logger.warning("plan step failed", exc_info=True)
        out = {}
    tables = [t for t in (out.get("tables") or []) if t in TABLE_SECTIONS]
    if not tables:
        tables = _guess_tables(state)
    steps = [str(s).strip() for s in (out.get("steps") or []) if str(s).strip()][:6]
    plan_obj = {
        "tables": tables,
        "steps": steps,
        "measure": str(out.get("measure") or ""),
        "filters": [str(f) for f in (out.get("filters") or [])],
        "group_by": [str(g) for g in (out.get("group_by") or [])],
        "order_limit": str(out.get("order_limit") or ""),
        "join": str(out.get("join") or ""),
    }
    settings = get_settings()
    emit("plan", "Planned the analysis", "done",
         detail="Tables: " + ", ".join(settings.table_map.get(t, t) for t in tables),
         items=steps)
    return {"plan": plan_obj}


_MEASURE_OPTIONS = ("ABHA IDs created", "Scan & Share transactions", "Scan & Pay transactions",
                    "Health records linked", "Facilities registered")

_KEYWORDS = {
    "scan_share": ("scan & share", "scan and share", "scan_share", "scan share"),
    "scan_pay": ("scan & pay", "scan and pay", "payment", "scan pay"),
    "top_indicators": ("abha", "health id"),
    "professionals_registry": ("hpr", "professional", "doctor", "nurse", "pharmacist"),
    "linked_trend": ("linked", "linking", "record", "prescription"),
    "linked_facility": ("bridge link", "active link"),
    "bridge_integrator": ("bridge", "integrator", "vendor", "milestone"),
    "facility_registry": ("facilit", "hfr", "hospital"),
}


def _guess_tables(state: GraphState) -> list[str]:
    """Fallback table choice if the plan step returned nothing usable."""
    text = (state["question"] + " " + json.dumps(state.get("interpretation") or {})).lower()
    for key, words in _KEYWORDS.items():
        if any(w in text for w in words):
            return [key]
    return ["facility_registry"]


def write_sql(state: GraphState) -> dict:
    attempt = state.get("attempts", 0) + 1
    err = state.get("sql_error")
    kind = state.get("error_kind")
    label = "Writing the SQL query" if attempt == 1 else (
        "Re-checking a query that returned no rows" if kind == "empty"
        else f"Fixing the SQL (attempt {attempt})")
    step_id = f"sql-{attempt}"
    emit(step_id, label, "running")

    question = state["question"]
    plan_obj = state.get("plan") or {}
    parts = [
        f"USER QUESTION:\n{question}",
        "CONFIRMED REQUEST:\n" + json.dumps(state.get("interpretation") or {}, ensure_ascii=False),
        "PLAN:\n" + json.dumps(plan_obj, ensure_ascii=False),
        _clarifications_block(state.get("clarifications")),
        "RESOLVED ENTITIES (use these LGD codes / date ranges directly):\n"
        + json.dumps(state.get("resolved") or {}, default=str),
        grounding_mod.filters_block(state.get("grounding")),
        f"CALLER ROLE: {state.get('role')} ({ROLE_ACCESS}) — stay within this access level.",
        _lang_note(question),
    ]
    if err and state.get("sql"):
        if kind == "empty":
            parts.append(
                "YOUR PREVIOUS SQL RAN BUT FOUND NO MATCHING DATA:\n" + state["sql"]
                + ("\nDiagnosis (each condition tested alone):\n" + "\n".join(state.get("diagnosis") or [])
                   if state.get("diagnosis") else "")
                + "\nRe-check filters against the documented coded values, DATETIME wrapping, the "
                "table's date range and geography codes. If the query is correct and the true "
                "answer is 'none', return the SAME SQL unchanged."
            )
        else:
            parts.append(
                "YOUR PREVIOUS SQL FAILED — fix it.\nFailed SQL:\n" + state["sql"]
                + f"\nError:\n{err}\n{prompts.REPAIR_HINTS}"
            )
    user = "\n\n".join(p for p in parts if p)
    try:
        out = get_llm_client().generate_json(
            prompts.sql_system(plan_obj.get("tables") or _guess_tables(state)), user,
            schema=prompts.SQL_SCHEMA, schema_name="sql",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("write_sql failed")
        emit(step_id, label, "error")
        return {"attempts": attempt, "sql_error": str(exc), "error_kind": "fatal"}

    sql = str(out.get("sql") or "").strip().rstrip(";").strip()
    emit(step_id, "Wrote the SQL query" if attempt == 1 else label, "done")
    update: dict[str, Any] = {
        "attempts": attempt,
        "sql": sql,
        "sql_error": None,
        "error_kind": None,
        "answer_template": str(out.get("answer_template") or state.get("answer_template") or ""),
        "chart_hint": out.get("chart") if isinstance(out.get("chart"), dict) else state.get("chart_hint"),
    }
    return update


def check_sql(state: GraphState) -> dict:
    """Deterministic gate: ASCII, SELECT-only + PII, RBAC, then a BigQuery dry run."""
    step_id = f"check-{state.get('attempts', 1)}"
    label = "Checking the query (safety, access, dry run)"
    emit(step_id, label, "running")
    sql = state.get("sql") or ""
    if not sql:
        emit(step_id, label, "error", detail="No SQL was produced")
        return {"sql_error": "The model returned no SQL.", "error_kind": "repairable"}
    if not sql.isascii():
        emit(step_id, label, "error", detail="Non-ASCII characters in SQL")
        return {"sql_error": "SQL contains non-ASCII characters (e.g. a Hindi alias). "
                             "All identifiers and aliases must be plain ASCII English.",
                "error_kind": "repairable"}
    v = validate_sql(sql)
    if not v.ok:
        fatal = bool(v.pii_hit) or (v.reason or "").startswith(("Non-SELECT", "Embedded non-SELECT"))
        emit(step_id, label, "error", detail="Blocked by the safety check" if fatal else v.reason)
        return {"sql_error": v.reason, "error_kind": "fatal" if fatal else "repairable"}
    lint = lint_sql(sql)
    if lint:
        emit(step_id, label, "error", detail="Join would double-count rows — fixing it")
        return {"sql_error": lint, "error_kind": "repairable"}
    # Data-aware checks: can this query be right, given what is in the tables?
    bq = get_bigquery_client()
    clar_text = " ".join(c.get("answer", "") for c in state.get("clarifications") or [])
    for check, detail in (
        (lambda: sql_verify.literal_check(sql, bq), "A filter value isn't in the data — fixing it"),
        (lambda: sql_verify.period_check(sql, state["question"], state.get("resolved"), clar_text),
         "The query added a date filter you didn't ask for — removing it"),
        (lambda: sql_verify.measure_check(sql), "The query counted rows instead of the measure — fixing it"),
        (lambda: sql_verify.breakdown_check(sql, state["question"], clar_text),
         "The query split the total into rows you didn't ask for — fixing it"),
        (lambda: sql_verify.fanout_check(sql, bq), "Join would double-count rows — fixing it"),
        (lambda: sql_verify.join_check(sql, bq)[0], "A join would silently drop most rows — fixing it"),
        (lambda: sql_verify.unasked_check(sql, state["question"] + " " + clar_text, state.get("grounding")),
         "The query added a filter you didn't ask for — removing it"),
    ):
        try:
            problem = check()
        except Exception:  # noqa: BLE001 - a verifier bug must never block an answer
            logger.warning("sql verification check failed", exc_info=True)
            problem = None
        if problem:
            emit(step_id, label, "error", detail=detail)
            return {"sql_error": problem, "error_kind": "repairable"}
    try:
        missing, add_tables = sql_verify.coverage_check(sql, state.get("grounding"))
    except Exception:  # noqa: BLE001
        logger.warning("coverage check failed", exc_info=True)
        missing, add_tables = None, []
    if missing:
        emit(step_id, label, "error", detail="The query skipped a filter matched to your words — fixing it")
        update: dict[str, Any] = {"sql_error": missing, "error_kind": "repairable"}
        if add_tables:
            plan_obj = dict(state.get("plan") or {})
            plan_obj["tables"] = list(dict.fromkeys(add_tables + list(plan_obj.get("tables") or [])))
            update["plan"] = plan_obj
        return update
    rb = check_rbac(sql, state.get("role", "viewer"))
    if not rb.allowed:
        emit(step_id, label, "error", detail="Outside your access level")
        return {"sql_error": rb.reason, "error_kind": "rbac"}
    dry = bq.dry_run(sql)
    if not dry.ok:
        emit(step_id, label, "error", detail="BigQuery rejected the query — fixing it")
        return {"sql_error": dry.error, "error_kind": "repairable"}
    try:
        caveats = sql_verify.join_check(sql, bq)[1]
    except Exception:  # noqa: BLE001
        caveats = []
    scanned = dry.bytes_processed
    detail = "Safe and valid" + (f" · ~{scanned / 1e6:.1f} MB to scan" if scanned else "")
    emit(step_id, "Query checked", "done", detail=detail, items=caveats or None)
    return {"sql_error": None, "error_kind": None, "caveats": caveats}


def run_query(state: GraphState) -> dict:
    step_id = f"run-{state.get('attempts', 1)}"
    emit(step_id, "Running the query on BigQuery", "running")
    res = get_bigquery_client().run_select(state["sql"])
    if not res.ok:
        emit(step_id, "Running the query on BigQuery", "error", detail="Execution error — fixing it")
        return {"sql_error": res.error, "error_kind": "repairable"}
    rows = _jsonable(res.rows)
    # SUM()/COUNT over nothing gives one all-NULL row: that is "no data" too.
    nothing = not rows or (len(rows) == 1 and all(v is None for v in rows[0].values()))
    if nothing:
        try:
            why = sql_verify.diagnose_empty(state["sql"], get_bigquery_client())
        except Exception:  # noqa: BLE001
            why = []
        if state.get("empty_sql") != state["sql"]:
            emit(step_id, "The query found no matching data", "done",
                 detail="Checking which condition matched nothing", items=why or None)
            return {"columns": res.columns, "rows": [],
                    "sql_error": "0 rows" + ("\n" + "\n".join(why) if why else ""),
                    "error_kind": "empty", "empty_sql": state["sql"], "diagnosis": why}
        rows = []
        emit(step_id, "Ran the query", "done", detail="No matching data", items=why or None)
        return {"columns": res.columns, "rows": [], "sql_error": None, "error_kind": None, "diagnosis": why}
    emit(step_id, "Ran the query", "done", detail=f"{len(rows)} row{'s' if len(rows) != 1 else ''}")
    return {"columns": res.columns, "rows": rows, "sql_error": None, "error_kind": None}


def analyze(state: GraphState) -> dict:
    rows, columns = state.get("rows") or [], state.get("columns") or []
    analysis = None
    if len(rows) >= 2:
        emit("analyze", "Analysing the results", "running")
        analysis = analyze_results(state["question"], columns, rows, get_llm_client())
        emit("analyze", "Analysed the results", "done")
    chart = _sanitize_chart(state.get("chart_hint"), columns, rows)
    if not rows:
        # Honest empty answer: say what matched nothing instead of a bare "0".
        why = state.get("diagnosis") or []
        answer = "I found no matching data for this question." + (
            " " + " ".join(w.rstrip(".") + "." for w in why) if why else "")
    else:
        answer = (analysis["summary"] if analysis and analysis.get("summary")
                  else _format_answer(state.get("answer_template") or "", columns, rows))
    if state.get("caveats"):
        answer += "\n\nNote: " + " ".join(state["caveats"])
    return {"result": {
        "action": "answer",
        "answer": answer,
        "sql": state.get("sql"),
        "columns": columns,
        "rows": rows,
        "chart": chart,
        "analysis": analysis,
        "execution_status": "success",
    }}


def finish(state: GraphState) -> dict:
    """Build the final payload for non-answer outcomes, then update the
    session history / confirmed context and the query log."""
    result = dict(state.get("result") or {})
    intent = state.get("intent")
    kind = state.get("error_kind")
    if not result:
        if intent == "chat":
            result = {"action": "chat", "message": state.get("message"),
                      "questions": [{"question": e, "options": []} for e in state.get("examples") or []]}
        elif intent == "out_of_scope":
            result = {"action": "out_of_scope", "message": state.get("message")}
        elif kind == "rbac":
            result = {"action": "out_of_scope", "message": state.get("sql_error"),
                      "execution_status": "rbac_blocked"}
        else:
            result = {"action": "error", "message": FAILURE_MESSAGE, "sql": state.get("sql") or None,
                      "execution_status": "rejected" if kind == "fatal" and state.get("sql") else "error"}
            emit("finish", "Could not answer this question", "error")
    resolved = state.get("resolved") or {}
    session_context = dict(state.get("session_context") or {})
    result.setdefault("columns", [])
    result.setdefault("rows", [])
    result["context_chips"] = _build_chips(resolved, session_context or None)
    result["interpretation"] = state.get("interpretation") or {}
    result["plan"] = state.get("plan") or {}
    result["error_message"] = state.get("sql_error")

    if result["action"] == "answer":
        geos = resolved.get("geography") or []
        if geos:
            session_context["state_lgd_code"] = geos[0].get("state_code")
            session_context["state_name"] = geos[0].get("state_name") or geos[0].get("name")
        if resolved.get("period"):
            p = resolved["period"]
            session_context.update(period_start=p.get("start"), period_end=p.get("end"),
                                   period_label=p.get("label"))

    shown = result.get("answer") or result.get("message") or ""
    history = list(state.get("history") or []) + [
        {"role": "user", "content": state["question"]},
        {"role": "assistant", "content": shown},
    ]
    if state.get("mode") == "interactive":
        try:
            from app.query_log.logger import log_query

            log_query(
                session_id=state.get("session_id") or "", user_id=state.get("username") or "",
                user_role=state.get("role") or "", original_question=state["question"],
                resolved_geography=resolved.get("geography"), resolved_period=resolved.get("period"),
                generated_sql=state.get("sql") or None,
                execution_status=result.get("execution_status", "n/a"),
                error_message=state.get("sql_error"),
                row_count=len(result["rows"]) if result["action"] == "answer" else None,
                response_shown=shown,
            )
        except Exception:  # noqa: BLE001 - logging must never break a turn
            logger.warning("query log write failed", exc_info=True)
    return {"result": result, "history": history[-20:], "session_context": session_context}


# --------------------------------------------------------------------------- #
# routing
# --------------------------------------------------------------------------- #
def route_after_understand(state: GraphState) -> str:
    if state.get("intent") != "data":
        return "finish"
    max_rounds = get_settings().clarify_max_rounds
    if (state.get("ambiguities") and state.get("mode") == "interactive"
            and state.get("clarify_rounds", 0) < max_rounds):
        return "ask_clarify"
    return "confirm" if _confirm_needed(state) else "plan"


def route_after_confirm(state: GraphState) -> str:
    return "plan" if state.get("confirmed") else "ground"


def _can_retry(state: GraphState) -> bool:
    return state.get("attempts", 0) < get_settings().sql_max_attempts


def route_after_check(state: GraphState) -> str:
    kind = state.get("error_kind")
    if kind is None:
        return "run_query"
    if kind == "repairable" and _can_retry(state):
        return "write_sql"
    return "finish"


def route_after_run(state: GraphState) -> str:
    kind = state.get("error_kind")
    if kind is None:
        return "analyze"
    if kind in ("repairable", "empty") and _can_retry(state):
        return "write_sql"
    if kind == "empty":  # out of attempts: an empty answer is still an answer
        return "analyze"
    return "finish"

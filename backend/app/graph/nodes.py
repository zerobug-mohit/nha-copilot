"""The steps (nodes) of the LangGraph chat pipeline.

Each node does ONE job, emits progress events for the UI via the stream writer,
and returns a partial state update. LLM steps are small and single-purpose;
geography/time resolution, SQL safety, RBAC and execution stay deterministic.

Nodes that pause for the user (ask_clarify, confirm) do NO work before calling
interrupt(): LangGraph re-runs a paused node from its first line when resumed.
"""
from __future__ import annotations

import datetime as _dt
from concurrent.futures import ThreadPoolExecutor
import decimal
import json
import logging
import re
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from app.config import get_settings
from app.db.bigquery_client import get_bigquery_client
from app.graph.plain import plain
from app.graph import grounding as grounding_mod
from app.graph import prompts
from app.graph import sql_fix, sql_verify
from app.graph.governance import TABLE_BLURBS, TABLE_SECTIONS
from app.graph.sql_lint import lint_sql
from app.graph.state import GraphState
from app.nl_to_sql import llm_cache
from app.nl_to_sql.client import get_llm_client as _raw_llm_client
from app.nl_to_sql.client import llm_step
from app.graph import speculate
from app.nl_to_sql.pipeline import (
    FAILURE_MESSAGE,
    _build_chips,
    _format_answer,
    _sanitize_chart,
    analyze_results,
    resolve_entities,
)
from app.nl_to_sql.prompt_builder import _is_devanagari
from app import guardrails
from app.graph import choice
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
def get_llm_client():
    """The model client; replies are reused for repeated prompts (llm_cache.py)."""
    return llm_cache.wrap(_raw_llm_client())


def emit(step: str, label: str, status: str, detail: str | None = None,
         items: list[str] | None = None) -> None:
    """Send one progress event to the UI (no-op when not streaming)."""
    # Officials never see table / column names or SQL fragments (plain.py).
    event: dict[str, Any] = {"type": "step", "id": step, "label": plain(label), "status": status}
    if detail:
        event["detail"] = plain(detail)
    if items:
        event["items"] = [plain(i) for i in items]
    captured = speculate.capture()
    if captured is not None:  # a background run while the confirm card waits
        captured.append(event)
        return
    try:
        writer = get_stream_writer()
    except Exception:  # noqa: BLE001 - outside a streaming run
        return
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


_DATA_ASK_RE = re.compile(
    r"\b(compare|comparison|show|list|how many|how much|which|top|bottom|trend|total|number of|count|rank|"
    r"vs|versus|growth|share|percent|percentage|performance|performing|adoption|usage|kitne|kitna|kitni|"
    r"dikhao|batao)\b|तुलना|कितने|कितना|दिखाओ|बताओ",
    re.IGNORECASE,
)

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
def guard(state: GraphState) -> dict:
    """Guardrails on the message, before any model sees it (app/guardrails.py).
    A blocked message ends the turn with a fixed reply; nothing reaches the
    model or BigQuery."""
    hit = guardrails.check_input(state.get("question"))
    if hit is None:
        return {"guard": None}
    logger.warning("guardrails: %s (%s) blocked a message from %s (%s): %.120r", hit.rule, hit.reason,
                   state.get("username"), state.get("role"), state.get("question"))
    return {"guard": hit.rule, "intent": "out_of_scope", "message": hit.message, "examples": guardrails.EXAMPLES}


def route_after_guard(state: GraphState) -> str:
    return "finish" if state.get("guard") else "resolve"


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
    # A request about data the model answered as "chat" (often a prose "please specify
    # which metric…") is a data request with something unclear: it must go through the
    # clarify flow (real options, the answer feeds back in), not a dead-end reply.
    if intent == "chat" and (resolved.get("geography") or resolved.get("ambiguous_geography")
                             or (state.get("grounding") or {}).get("filters")
                             or _DATA_ASK_RE.search(question)):
        logger.info("chat reply to a data request → treated as data with something unclear")
        intent = "data"
    interp = out.get("interpretation") if isinstance(out.get("interpretation"), dict) else {}
    interp = {k: str(v).strip() for k, v in interp.items() if str(v or "").strip()}
    # The period is decided in code (time_resolver), never by the model: the
    # confirm card shows exactly the dates the query will use.
    period = resolved.get("period") or {}
    if intent == "data" and period.get("start"):
        span = (f"{_dt.date.fromisoformat(period['start']):%d %b %Y} – "
                f"{_dt.date.fromisoformat(period['end']) - _dt.timedelta(days=1):%d %b %Y}")
        interp["period"] = f"{period.get('label')} ({span})"
        if period.get("note"):
            interp["notes"] = (interp.get("notes", "") + " " + period["note"]).strip()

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
    # Guardrail G7: conversation stays on the tool and its data.
    # (also an out-of-scope reply to an off-topic message: the reply is ours, not the model's)
    if intent in ("chat", "out_of_scope") and not guardrails.on_topic_chat(question):
        logger.info("guardrails: G7 off-topic %s redirected", intent)
        message, out["examples"] = guardrails.OFF_TOPIC_MESSAGE, guardrails.EXAMPLES
    elif intent in ("chat", "out_of_scope") and len(message) > 700:
        message = message[:700].rsplit(" ", 1)[0] + "…"
    return {
        "intent": intent,
        "message": message,
        "examples": [str(e).strip() for e in (out.get("examples") or []) if str(e).strip()][:3],
        "interpretation": interp,
        "ambiguities": ambiguities,
        "grounding": grounding,
    }


# --------------------------------------------------------------------------- #
# doubt: the reasoning step, and questions raised later in the turn
# --------------------------------------------------------------------------- #
_ABOUT_TO_DIM = {"measure": "metric", "metric": "metric", "scope": "filter", "period": "period",
                 "breakdown": "breakdown", "base": "other", "qualifier": "other", "ranking": "metric"}


def _vet_doubts(raw: list, state: GraphState, evidence: bool = False) -> list[dict]:
    """Model-raised doubts → questions worth asking. Drops what the question, the
    user's answers or the data already settle (same rules as understand's).

    evidence=True: the data has just contradicted the obvious reading (e.g. nothing
    passed a threshold), so the "the question already says so" rules do not apply —
    only the basic checks (well-formed, not asked before, right script)."""
    question = state["question"]
    asked = {P_norm(c.get("question", "")) for c in state.get("clarifications") or []}
    answered = " ".join(c.get("answer", "") for c in state.get("clarifications") or []).lower()
    resolved = state.get("resolved") or {}
    out: list[dict] = []
    for d in raw or []:
        if not isinstance(d, dict):
            continue
        q = str(d.get("question") or "").strip()
        opts = [str(o).strip() for o in (d.get("options") or []) if str(o).strip()][:4]
        if not q or len(opts) < 2 or P_norm(q) in asked:
            continue
        if not _same_script(question, q + " " + " ".join(opts)):
            logger.info("dropped doubt in the wrong script: %r", q[:80])
            continue
        if any(o.lower() in answered for o in opts if len(o) > 3):
            continue  # the user already chose one of these
        about = str(d.get("about") or "").lower()
        amb = {"question": q, "options": opts, "about": about, "dimension": _ABOUT_TO_DIM.get(about, "other")}
        why = None if evidence else grounding_mod.settled(amb, question, state.get("grounding"), False)
        if why:
            logger.info("dropped settled doubt %r: %s", q, why)
            continue
        if amb["dimension"] == "period" and (resolved.get("period") or not _VAGUE_TIME_RE.search(question)):
            continue  # a period is resolved, or missing with a default (full data)
        out.append(amb)
    return out[:2]


def _same_script(question: str, text: str) -> bool:
    """Devanagari question → Devanagari reply allowed; Latin question → no Devanagari."""
    return _is_devanagari(question) or not _is_devanagari(text)


def P_norm(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").lower()).strip()


def reason(state: GraphState) -> dict:
    """Think before answering: list the ways the question could be read; when they
    give different numbers and nothing settles which, ask (doubt → question)."""
    rounds = state.get("clarify_rounds", 0)
    emit("reason", "Checking whether anything is unclear", "running")
    interp = dict(state.get("interpretation") or {})
    places = ", ".join(str(g.get("name")) for g in (state.get("resolved") or {}).get("geography") or [])
    user = "\n\n".join(p for p in [
        _history_block(state.get("history")),
        f"USER QUESTION:\n{state['question']}",
        _clarifications_block(state.get("clarifications")) or "USER'S ANSWERS SO FAR: none",
        "HOW AN EARLIER STEP UNDERSTOOD IT:\n" + json.dumps(interp, ensure_ascii=False),
        _period_block(state.get("resolved")) or "PERIOD: none given (default: the full data)",
        f"RESOLVED PLACES: {places}" if places else "RESOLVED PLACES: none (default: all India)",
        grounding_mod.filters_block(state.get("grounding")),
        _lang_note(state["question"]),
    ] if p)
    try:
        with llm_step("reason"):
            out = get_llm_client().generate_json(prompts.reason_system(), user,
                                                 schema=prompts.REASON_SCHEMA, schema_name="reasoning")
    except Exception:  # noqa: BLE001 - reasoning is an aid; the confirm card still shows the reading
        logger.warning("reason step failed", exc_info=True)
        emit("reason", "Checked for anything unclear", "done")
        return {}
    logger.info("reasoning: %s | readings=%d", str(out.get("reasoning") or "")[:400],
                len(out.get("readings") or []))
    doubts = _vet_doubts(out.get("doubts"), state)
    wrong_script = [d for d in out.get("doubts") or [] if isinstance(d, dict) and not _same_script(
        state["question"], f"{d.get('question', '')} {' '.join(map(str, d.get('options') or []))}")]
    if wrong_script and not doubts:
        # Small models drift into Hindi on English questions: ask once more, explicitly.
        try:
            with llm_step("reason"):
                out2 = get_llm_client().generate_json(
                    prompts.reason_system(), user + "\n\nIMPORTANT: the question is in ENGLISH (Latin script). "
                    "Write every question, option and assumption in English — no Devanagari.",
                    schema=prompts.REASON_SCHEMA, schema_name="reasoning")
            out, doubts = out2, _vet_doubts(out2.get("doubts"), state)
        except Exception:  # noqa: BLE001
            logger.warning("reason re-ask failed", exc_info=True)
    assumptions = [str(a).strip() for a in (out.get("assumptions") or []) if str(a).strip()
                   and _same_script(state["question"], str(a))][:3]
    if assumptions:
        interp["assumptions"] = " ".join(a.rstrip(".") + "." for a in assumptions)
    can_ask = state.get("mode") == "interactive" and rounds < get_settings().clarify_max_rounds
    if doubts and can_ask:
        emit("reason", "Found something to check with you", "done")
        return {"ambiguities": doubts, "clarify_stage": "early", "interpretation": interp,
                "message": state.get("message") or ""}
    emit("reason", "Nothing unclear", "done")
    return {"interpretation": interp, "ambiguities": []}


def _late_question(state: GraphState, doubts: list[dict], lead: str) -> dict | None:
    """Ask after confirmation (planning doubt, rescue) — within the late-round budget."""
    if not doubts or state.get("mode") != "interactive":
        return None
    if state.get("late_rounds", 0) >= get_settings().clarify_late_max_rounds:
        return None
    return {"ambiguities": doubts[:1], "clarify_stage": "late", "message": lead}


def rescue(state: GraphState) -> dict:
    """Every attempt failed. Before giving up, reason about WHY: if something in the
    request is unclear, ask the user (then plan again) instead of failing."""
    emit("rescue", "Working out what is unclear", "running")
    fails = (state.get("failures") or [])[-3:]
    if state.get("sql") and state.get("sql_error") and not any(f["sql"] == state["sql"] for f in fails):
        fails = fails + [{"sql": state["sql"], "error": state["sql_error"]}]
    user = "\n\n".join(p for p in [
        f"USER QUESTION:\n{state['question']}",
        "CONFIRMED REQUEST:\n" + json.dumps(state.get("interpretation") or {}, ensure_ascii=False),
        _clarifications_block(state.get("clarifications")),
        "\n".join(f"--- Rejected attempt {i} ---\n{f['sql'][:1500]}\nWhy: {f['error'][:600]}"
                  for i, f in enumerate(fails, 1)),
        ("--- The last query ran but NOTHING passed its threshold ---\n" + (state.get("sql") or "")[:1500]
         + "\n" + "\n".join(state.get("diagnosis") or [])
         + "\nCould the question be read another way that changes the result (e.g. what total a share "
         "is of, which period it is compared with)? If so, ask which one the official means."
         if _empty_answer(state) else ""),
        _lang_note(state["question"]),
    ] if p)
    try:
        with llm_step("rescue"):
            out = get_llm_client().generate_json(prompts.rescue_system(), user,
                                                 schema=prompts.RESCUE_SCHEMA, schema_name="rescue")
    except Exception:  # noqa: BLE001
        logger.warning("rescue step failed", exc_info=True)
        out = {}
    logger.info("rescue: unclear=%s %s", out.get("unclear"), str(out.get("reasoning") or "")[:300])
    doubts = _vet_doubts([{"about": "other", "question": out.get("question"), "options": out.get("options")}]
                         if out.get("unclear") else [], state,
                         evidence=_empty_answer(state))
    ask = _late_question(state, doubts, "I need one more detail to answer this reliably:")
    if ask:
        emit("rescue", "I need one more detail from you", "done")
        return ask
    emit("rescue", "Could not resolve it", "error")
    return {}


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


def _question_payload(a: dict) -> dict:
    """A clarifying question for the UI, with single/multi-select decided in code (choice.py)."""
    multi, options = choice.selection(a)
    return {"question": a["question"], "options": options, "multi": multi}


def ask_clarify(state: GraphState) -> dict:
    """PAUSE: show the clarifying questions; resume with the user's answers.

    Resume value: {"answers": [{"question", "answer"}], "note": "free text"}
    (a plain string is accepted as a free-text answer)."""
    reply = interrupt({
        "type": "clarify",
        "message": state.get("message") or "",
        "questions": [_question_payload(a) for a in state.get("ambiguities") or []],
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
    late = state.get("clarify_stage") == "late"
    emit(f"clarify-l{state.get('late_rounds', 0) + 1}" if late else "clarify", "Got your answers", "done")
    answers_text = " ".join(c["answer"] for c in clar)
    update: dict[str, Any] = {
        "clarifications": clar,
        "ambiguities": [],
        "resolved": _merge_resolved(state["question"], answers_text, _today(state)),
    }
    if late:
        # Asked after confirmation: plan again with the answer, with a fresh attempt budget.
        update.update({"late_rounds": state.get("late_rounds", 0) + 1, "attempts": 0, "failures": [],
                       "sql": "", "sql_error": None, "error_kind": None, "empty_sql": None,
                       "empty_doubt": False, "rows": [], "diagnosis": []})
    else:
        update["clarify_rounds"] = state.get("clarify_rounds", 0) + 1
    return update


def confirm(state: GraphState, config: RunnableConfig = None) -> dict:  # type: ignore[assignment]
    """PAUSE: "Here's what I understood — correct?"

    Resume value: {"confirmed": true} or {"confirmed": false, "correction": "..."}.

    While the card waits, the steps after a "yes" run in the background on this
    exact state (speculate.py); they are reused only if nothing changed."""
    thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
    if get_settings().precompute_on_confirm and state.get("mode") == "interactive":
        speculate.start(thread_id, dict(state), _SPEC_NODES, _SPEC_ROUTES, context=_spec_context(thread_id))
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
    speculate.cancel(thread_id)  # the card was corrected: the work done ahead is for another request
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
    emit(_sid(state, "plan"), "Planning the analysis", "running")
    question = state["question"]
    user = "\n\n".join(p for p in [
        f"USER QUESTION:\n{question}",
        "CONFIRMED REQUEST:\n" + json.dumps(state.get("interpretation") or {}, ensure_ascii=False),
        _clarifications_block(state.get("clarifications")),
        "RESOLVED ENTITIES:\n" + json.dumps(state.get("resolved") or {}, default=str),
        _period_block(state.get("resolved")),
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
    doubt = out.get("doubt") if isinstance(out.get("doubt"), dict) else {}
    ask = _late_question(state, _vet_doubts([dict(doubt, about="other")] if doubt.get("question") else [],
                                            state), "Before I run this, one more thing:")
    if ask:
        emit(_sid(state, "plan"), "One more detail needed", "done")
        return {"plan": plan_obj, **ask}
    emit(_sid(state, "plan"), "Planned the analysis", "done", items=steps)
    return {"plan": plan_obj, "ambiguities": []}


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


def _sid(state: GraphState, base: str) -> str:
    """Progress-step id; steps re-run after a late question get a fresh id."""
    r = state.get("late_rounds", 0)
    return f"{base}-r{r}" if r else base


def _period_block(resolved: dict | None) -> str:
    """The period, decided in code: the model uses it, never computes its own."""
    p = (resolved or {}).get("period") or {}
    if not p.get("start"):
        return ""
    return (f"PERIOD (decided — use exactly, do not compute dates yourself): {p.get('label')} = "
            f"DATE(<date column>) >= '{p['start']}' AND DATE(<date column>) < '{p['end']}'. "
            "Never use CURRENT_DATE() or today's date." + (f" Note: {p['note']}" if p.get("note") else ""))


def _error_tag(err: str) -> str:
    """'DOUBLE COUNTING: …' → 'DOUBLE COUNTING'; database errors → 'BIGQUERY'."""
    m = re.match(r"\s*([A-Z][A-Z ,'/-]{3,60}?):", err or "")
    return m.group(1).strip() if m else "BIGQUERY"


def _repair_block(failures: list[dict]) -> str:
    """Every rejected query of this turn with its reason, so the model does not
    cycle back to an earlier mistake; a repeated mistake asks for a fresh query."""
    lines = ["YOUR EARLIER QUERIES FOR THIS QUESTION WERE REJECTED. Do not repeat any of these mistakes."]
    for i, f in enumerate(failures[-3:], 1):
        lines.append(f"--- Rejected query {i} ---\n{f['sql'][:2500]}\nWhy it was rejected:\n{f['error'][:1200]}")
    tags = [_error_tag(f["error"]) for f in failures]
    if len(tags) >= 2 and tags[-1] in tags[:-1]:
        lines.append(f"The same problem ({tags[-1]}) has now happened more than once: do NOT edit the old "
                     "query. Write a NEW, simpler query from scratch that follows the matching QUERY "
                     "PATTERN exactly.")
    else:
        lines.append("Fix the latest query so it addresses the reason above.")
    lines.append(prompts.REPAIR_HINTS)
    return "\n".join(lines)


def _missing_final_select(sql: str) -> bool:
    """A WITH chain that ends after its last CTE: no final SELECT (a small-model habit)."""
    if not re.match(r"\s*WITH\b", sql or "", re.IGNORECASE):
        return False
    depth, last_close, in_str = 0, -1, None
    for i, ch in enumerate(sql):
        if in_str:
            in_str = None if ch == in_str else in_str
        elif ch in "'\"`":
            in_str = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                last_close = i
    return depth == 0 and last_close > 0 and not sql[last_close + 1:].strip(" \n\t,;")


_FINAL_SELECT_SCHEMA = {"type": "object", "properties": {"final_select": {"type": "string"}},
                        "required": ["final_select"]}


def _complete_final_select(sql: str, context: str) -> str:
    """Ask for ONLY the missing final SELECT (the model's intent, not a guess by code)."""
    try:
        out = get_llm_client().generate_json(
            "You write BigQuery SQL. The query below defines CTEs but has NO final SELECT. Write ONLY the "
            "final SELECT statement (it starts with SELECT and reads from the CTEs) that answers the request: "
            "apply every threshold, filter and ordering the request needs. Plain ASCII. Return JSON: "
            '{"final_select": "SELECT ..."}',
            f"{context}\n\nCTEs WRITTEN SO FAR (no final SELECT):\n{sql}",
            schema=_FINAL_SELECT_SCHEMA, schema_name="final_select")
        tail = str(out.get("final_select") or "").strip().rstrip(";")
    except Exception:  # noqa: BLE001 - the checks will report the incomplete query
        logger.warning("final-select completion failed", exc_info=True)
        return sql
    if not re.match(r"\s*SELECT\b", tail, re.IGNORECASE):
        return sql
    logger.info("completed a WITH chain that had no final SELECT")
    return f"{sql}\n{tail}"


def write_sql(state: GraphState) -> dict:
    attempt = state.get("attempts", 0) + 1
    err = state.get("sql_error")
    kind = state.get("error_kind")
    label = "Writing the SQL query" if attempt == 1 else (
        "Re-checking a query that returned no rows" if kind == "empty"
        else f"Fixing the SQL (attempt {attempt})")
    step_id = _sid(state, f"sql-{attempt}")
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
        _period_block(state.get("resolved")),
        grounding_mod.filters_block(state.get("grounding")),
        f"CALLER ROLE: {state.get('role')} ({ROLE_ACCESS}) — stay within this access level.",
        _lang_note(question),
    ]
    failures = list(state.get("failures") or [])
    if err and state.get("sql") and kind != "empty":
        failures.append({"sql": state["sql"], "error": err})
    if err and state.get("sql"):
        if kind == "empty":
            parts.append(
                "YOUR PREVIOUS SQL RAN BUT FOUND NO MATCHING DATA:\n" + state["sql"]
                + ("\nDiagnosis (each condition tested alone):\n" + "\n".join(state.get("diagnosis") or [])
                   if state.get("diagnosis") else "")
                + "\nRe-check filters against the documented coded values, DATETIME wrapping, the "
                "table's date range and geography codes. If a threshold on a computed value (a share, "
                "percentage, rate or ratio) matched nothing, re-read the question and check the value "
                "is computed exactly as asked — above all, what TOTAL a share is OF (\"X% of total "
                "ABHA IDs in the last 6 months\" = each one's count in that period ÷ the total of ALL of "
                "them in that SAME period, not of its own all-time total). If the query is correct and "
                "the true answer is 'none', return the SAME SQL unchanged."
            )
        else:
            parts.append(_repair_block(failures))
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
    rejected = {" ".join(f["sql"].split()).lower() for f in failures}
    if sql and " ".join(sql.split()).lower() in rejected:
        # Small models often resend the rejected query verbatim: say so and ask again now.
        logger.info("model resent a rejected query; asking for a different one")
        try:
            again = get_llm_client().generate_json(
                prompts.sql_system(plan_obj.get("tables") or _guess_tables(state)),
                user + "\n\nYOU JUST RETURNED A QUERY THAT WAS ALREADY REJECTED, UNCHANGED. Write a "
                "DIFFERENT query from scratch that fixes the reason given, following the matching QUERY PATTERN.",
                schema=prompts.SQL_SCHEMA, schema_name="sql")
            new_sql = str(again.get("sql") or "").strip().rstrip(";").strip()
            if new_sql:
                sql, out = new_sql, again
        except Exception:  # noqa: BLE001
            logger.warning("re-ask after a repeated query failed", exc_info=True)
    if _missing_final_select(sql):
        sql = _complete_final_select(sql, user)
    emit(step_id, "Wrote the SQL query" if attempt == 1 else label, "done")
    update: dict[str, Any] = {
        "attempts": attempt,
        "failures": failures,
        "sql": sql,
        "sql_error": None,
        "error_kind": None,
        "answer_template": str(out.get("answer_template") or state.get("answer_template") or ""),
        "chart_hint": out.get("chart") if isinstance(out.get("chart"), dict) else state.get("chart_hint"),
    }
    return update


def check_sql(state: GraphState) -> dict:
    """Repair mechanical mistakes in code (sql_fix), then run the checks on the result."""
    sql = state.get("sql") or ""
    clar = " ".join(c.get("answer", "") for c in state.get("clarifications") or [])
    fixed, notes = (sql_fix.autofix(sql, get_bigquery_client(), state.get("question", "") + " " + clar)
                    if sql and sql.isascii() else (sql, []))
    if notes:
        logger.info("sql auto-fixed: %s", "; ".join(notes))
    # Guardrail G3: a list of raw rows (no aggregation) is cut to a short list.
    capped, cap = guardrails.cap_rows(fixed) if fixed and fixed.isascii() else (fixed, None)
    if cap:
        logger.info("guardrails: raw-row list capped at %d rows", cap)
    out = _check_sql(state, capped)
    out["list_cap"] = cap  # run_query tells the user only when the cap actually cut the list
    return {"sql": capped, **out} if (notes or cap) else out


def _check_sql(state: GraphState, sql: str) -> dict:
    """Deterministic gate: ASCII, SELECT-only + PII, RBAC, then a BigQuery dry run."""
    step_id = _sid(state, f"check-{state.get('attempts', 1)}")
    label = "Checking the query (safety, access, dry run)"
    emit(step_id, label, "running")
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
        emit(step_id, label, "error", detail="Blocked by the safety check" if fatal
             else "The query had a mistake — fixing it")
        return {"sql_error": v.reason, "error_kind": "fatal" if fatal else "repairable"}
    lint = lint_sql(sql)
    if lint:
        emit(step_id, label, "error", detail="Join would double-count rows — fixing it")
        return {"sql_error": lint, "error_kind": "repairable"}
    # Data-aware checks: can this query be right, given what is in the tables?
    # They are independent, and several wait on BigQuery, so they all start at
    # once (with the dry run and the join check); results are then read in the
    # same priority order as before, so the first problem reported is unchanged.
    bq = get_bigquery_client()
    clar_text = " ".join(c.get("answer", "") for c in state.get("clarifications") or [])

    def _safe(fn, default=None):
        try:
            return fn()
        except Exception:  # noqa: BLE001 - a verifier bug must never block an answer
            logger.warning("sql verification check failed", exc_info=True)
            return default

    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="sqlcheck") as pool:
        f_dry = pool.submit(bq.dry_run, sql)
        f_join = pool.submit(_safe, lambda: sql_verify.join_check(sql, bq), (None, []))
        checks = (
            (lambda: sql_verify.literal_check(sql, bq), "A filter value isn't in the data — fixing it"),
            (lambda: sql_verify.period_check(sql, state["question"], state.get("resolved"), clar_text),
             "The query added a date filter you didn't ask for — removing it"),
            (lambda: sql_verify.period_match_check(sql, state["question"] + " " + clar_text, state.get("resolved")),
             "The query didn't use the period you asked for — fixing it"),
            (lambda: sql_verify.measure_check(sql), "The query counted rows instead of the measure — fixing it"),
            (lambda: sql_verify.breakdown_check(sql, state["question"], clar_text),
             "The query split the total into rows you didn't ask for — fixing it"),
            (lambda: sql_verify.fanout_check(sql, bq), "Join would double-count rows — fixing it"),
            (lambda: (f_join.result() or (None, []))[0], "A join would silently drop most rows — fixing it"),
            (lambda: sql_verify.unasked_check(sql, state["question"] + " " + clar_text, state.get("grounding")),
             "The query added a filter you didn't ask for — removing it"),
        )
        futures = [pool.submit(_safe, fn) for fn, _ in checks]
        for f, (_, detail) in zip(futures, checks):
            problem = f.result()
            if problem:
                emit(step_id, label, "error", detail=detail)
                return {"sql_error": problem, "error_kind": "repairable"}
        dry = f_dry.result()
        join = f_join.result() or (None, [])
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
    if not dry.ok:
        # Some database errors have a mechanical, provably safe fix: apply it and re-check.
        fixed, notes = sql_fix.fix_from_error(sql, dry.error, bq)
        if notes and not state.get("_error_fixed"):
            logger.info("sql fixed from database error: %s", "; ".join(notes))
            return {"sql": fixed, **_check_sql({**state, "_error_fixed": True}, fixed)}
        emit(step_id, label, "error", detail="BigQuery rejected the query — fixing it")
        return {"sql_error": dry.error, "error_kind": "repairable"}
    caveats = join[1] or []
    scanned = dry.bytes_processed
    detail = "Safe and valid" + (f" · ~{scanned / 1e6:.1f} MB to scan" if scanned else "")
    emit(step_id, "Query checked", "done", detail=detail, items=caveats or None)
    return {"sql_error": None, "error_kind": None, "caveats": caveats}


def run_query(state: GraphState) -> dict:
    step_id = _sid(state, f"run-{state.get('attempts', 1)}")
    emit(step_id, "Running the query on BigQuery", "running")
    res = get_bigquery_client().run_select(state["sql"], max_rows=get_settings().bq_max_result_rows)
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
                    "error_kind": "empty", "empty_sql": state["sql"], "diagnosis": why,
                    "empty_doubt": sql_verify.threshold_empty(why)}
        rows = []
        emit(step_id, "Ran the query", "done", detail="No matching data", items=why or None)
        return {"columns": res.columns, "rows": [], "sql_error": None, "error_kind": None, "diagnosis": why,
                # nothing passed a threshold: maybe the question can be read another way
                "empty_doubt": sql_verify.threshold_empty(why)}
    try:
        implausible = sql_verify.result_check(state["question"], res.columns, rows, state.get("resolved"),
                                              state.get("grounding"), state.get("failures"))
    except Exception:  # noqa: BLE001 - a checker bug must never block an answer
        logger.warning("result check failed", exc_info=True)
        implausible = None
    if implausible:
        emit(step_id, "Ran the query", "error", detail="The result doesn't add up — re-checking the query")
        return {"sql_error": implausible, "error_kind": "repairable"}
    emit(step_id, "Ran the query", "done", detail=f"{len(rows)} row{'s' if len(rows) != 1 else ''}")
    out = {"columns": res.columns, "rows": rows, "sql_error": None, "error_kind": None, "empty_doubt": False}
    cap = state.get("list_cap")
    max_paged = get_settings().guard_max_paged_rows
    if cap and len(rows) >= cap:  # guardrail G3: a list cut at the cap; more come a page at a time
        out["caveats"] = list(state.get("caveats") or []) + [
            f"This list stops at {cap} rows (lists are shown {cap} at a time). Use \"Next {cap} rows\" for more, "
            f"up to {max_paged:,}, or narrow the question."]
        out["page"] = {"size": cap, "offset": 0, "has_more": True, "max_rows": max_paged}
    elif res.truncated:  # guardrail G3: no answer carries more than bq_max_result_rows rows
        logger.info("guardrails: result cut to %d rows", len(rows))
        out["caveats"] = list(state.get("caveats") or []) + [
            f"The result had more rows than can be shown; only the first {len(rows):,} are included. "
            f"Narrow the question (for example to one state) to see the rest."]
    return out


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
        **({"page": state["page"]} if state.get("page") else {}),
    }}


# Why the last query was rejected, in words an official understands (keyed by
# the tag each check puts at the start of its message; see sql_verify / sql_lint).
_FAILURE_REASONS = {
    "DOUBLE COUNTING": "the way it attached names to the numbers would have counted some rows more than once",
    "WRONG TOTALS": "the way it attached names to the numbers would have counted some rows more than once",
    "UNNECESSARY JOIN THAT DROPS ROWS": "combining two sources of data would have silently dropped most rows",
    "INVENTED PERIOD": "it kept adding a date range you did not ask for",
    "PERIOD MISMATCH": "it could not keep to the period you asked for",
    "INVENTED BREAKDOWN": "it kept splitting the answer into rows you did not ask for",
    "WRONG MEASURE": "it kept counting rows instead of adding up the actual numbers",
    "IMPLAUSIBLE RESULT": "the numbers it produced were not possible (for example, a share above 100%)",
    "FILTERS THE USER DID NOT ASK FOR": "it kept adding filters you did not ask for",
    "FILTER VALUES THAT DO NOT EXIST IN THE DATA": "it kept filtering on values that do not exist in the data",
    "THE QUERY DOES NOT MATCH THE FILTERS VERIFIED": "it kept leaving out a filter matched to your words",
    "BIGQUERY": "the database rejected the query it wrote",
}


def _failure_message(state: GraphState) -> str:
    """An honest 'could not answer': what went wrong and what to try."""
    err = state.get("sql_error") or ""
    if state.get("error_kind") != "repairable" or not err:
        return FAILURE_MESSAGE
    tag = _error_tag(err)
    reason = next((r for t, r in _FAILURE_REASONS.items() if tag.startswith(t) or t.startswith(tag)),
                  "the query it wrote kept failing my accuracy checks")
    return (f"I couldn't build a query I can trust for this question: {reason}. I stopped rather than "
            "show you a number that may be wrong. You could try asking it in smaller steps (for example, "
            "the totals by state first), or rephrase it. This has been logged for review.")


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
            # "Try asking" buttons: the model's examples, else the standard ones (valid for every role)
            examples = state.get("examples") or guardrails.EXAMPLES
            result = {"action": "out_of_scope", "message": state.get("message"),
                      "questions": [{"question": e, "options": []} for e in examples]}
        elif kind == "rbac":
            result = {"action": "out_of_scope", "message": state.get("sql_error"),
                      "execution_status": "rbac_blocked"}
        else:
            result = {"action": "error", "message": _failure_message(state), "sql": state.get("sql") or None,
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

            result["query_id"] = log_query(  # the 👍/👎 on this answer refers to it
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
    if get_settings().clarify_reasoning:
        return "reason"
    return "confirm" if _confirm_needed(state) else "plan"


def route_after_reason(state: GraphState) -> str:
    if state.get("ambiguities") and state.get("clarify_stage") == "early":
        return "ask_clarify"
    return "confirm" if _confirm_needed(state) else "plan"


def route_after_clarify(state: GraphState) -> str:
    return "plan" if state.get("late_rounds", 0) and state.get("clarify_stage") == "late" else "ground"


def route_after_plan(state: GraphState) -> str:
    return "ask_clarify" if state.get("ambiguities") and state.get("clarify_stage") == "late" else "write_sql"


def route_after_rescue(state: GraphState) -> str:
    if state.get("ambiguities") and state.get("clarify_stage") == "late":
        return "ask_clarify"
    # Came from an empty answer (the query ran fine, nothing matched): nothing to
    # ask, so the honest "none" answer stands.
    return "analyze" if _empty_answer(state) else "finish"


def _empty_answer(state: GraphState) -> bool:
    """The last query ran and matched nothing, and nothing passed a threshold —
    as opposed to a query that could not be built or run."""
    return bool(state.get("empty_doubt")) and state.get("error_kind") in (None, "empty")


def _rescue_or_finish(state: GraphState) -> str:
    """Out of attempts: try to find what is unclear (interactive) before failing."""
    if (state.get("mode") == "interactive"
            and state.get("late_rounds", 0) < get_settings().clarify_late_max_rounds):
        return "rescue"
    return "finish"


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
    if kind == "repairable":
        return _rescue_or_finish(state)
    return "finish"


def route_after_run(state: GraphState) -> str:
    kind = state.get("error_kind")
    if kind is None:
        # An empty answer to a threshold nobody passes is a doubt, not an answer:
        # let rescue check whether the question has another reading worth asking about.
        if state.get("empty_doubt") and not state.get("rows") and _rescue_or_finish(state) == "rescue":
            return "rescue"
        return "analyze"
    if kind in ("repairable", "empty") and _can_retry(state):
        return "write_sql"
    if kind == "empty":  # out of attempts: an empty answer is still an answer…
        # …unless nothing passed a threshold: that is a doubt about the reading (ask).
        if state.get("empty_doubt") and _rescue_or_finish(state) == "rescue":
            return "rescue"
        return "analyze"
    if kind == "repairable":
        return _rescue_or_finish(state)
    return "finish"


# --------------------------------------------------------------------------- #
# Work ahead while the confirm card waits (speculate.py): the nodes after "yes"
# and the same routing the graph uses between them.
# --------------------------------------------------------------------------- #
_SPEC_NODES = {"plan": plan, "write_sql": write_sql, "check_sql": check_sql}
_SPEC_ROUTES = {
    "plan": route_after_plan,
    "write_sql": lambda s: "finish" if s.get("error_kind") == "fatal" else "check_sql",
    "check_sql": route_after_check,
}


def _spec_context(thread_id: str | None):
    """Run at the start of the background thread: the work ahead belongs to this
    turn, so its model replies join the turn's cache scope (written only if the
    turn ends with an answer)."""
    return lambda: llm_cache.attach(thread_id)


def ahead(name: str, fn):
    """Graph node wrapper: use the step computed while the confirm card waited,
    if it was computed from exactly this state; otherwise run the node live."""
    def node(state: GraphState, config: RunnableConfig = None) -> dict:  # type: ignore[assignment]
        thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
        hit = speculate.take(thread_id, name, dict(state))
        if hit is None:
            return fn(state)
        update, events = hit
        try:
            writer = get_stream_writer()
        except Exception:  # noqa: BLE001
            writer = None
        if writer is not None:
            for ev in events:
                writer(ev)
        return update
    node.__name__ = name
    return node

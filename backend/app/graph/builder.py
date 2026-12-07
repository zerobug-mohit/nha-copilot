"""Assembles the LangGraph chat pipeline and exposes run helpers.

    resolve → ground (match words to real values) → understand
       understand ─┬─ chat / out_of_scope ───────────────────────────────────┐
                   ├─ unsure (model/data) → ask_clarify (PAUSE) → ground → … │
                   └─ reason (list the readings; differ? → ask_clarify)      │
                        └─ clear → confirm (PAUSE) ─┬─ no → ground → …       │
                                                    └─ yes → plan            │
    plan ─┬─ doubt while planning → ask_clarify (PAUSE, late) → plan          │
          └─ write_sql → check_sql ─┬─ ok → run_query ─┬─ rows → analyze ────┤
                 ▲                  │                  └─ 0 rows (once) ─┐   │
                 └──── repair ──────┴──── error (≤ sql_max_attempts) ────┘   │
             attempts exhausted → rescue ─┬─ something unclear → ask_clarify │
                                          │   (PAUSE, late) → plan           │
                                          └─ technical → finish ◀────────────┘
    0 rows that stand because nothing passed a threshold ("share < 20") → rescue
    too: another reading of the question (share of which total?) is asked about;
    with nothing to ask, the honest "none" answer goes on to analyze.

Doubt never ends in a guess or a silent failure: the tool asks — up front
(reason), while planning, or after failed attempts (rescue).

Interactive chat runs with a SQLite checkpointer so a paused turn (clarify /
confirm) survives between HTTP requests and server restarts; thread id =
"<username>:<session_id>". `run_auto` runs the same graph with no pauses
(Explorer, evals).
"""
from __future__ import annotations

import logging
import sqlite3
import uuid
from functools import lru_cache
from typing import Any, Iterator

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.config import get_settings
from app.graph import nodes, speculate
from app.nl_to_sql import llm_cache
from app.graph.state import TURN_DEFAULTS, GraphState
from app.graph.plain import plain_all, plain_result

logger = logging.getLogger(__name__)


def build_graph() -> StateGraph:
    g = StateGraph(GraphState)
    g.add_node("guard", nodes.guard)
    g.add_node("resolve", nodes.resolve)
    g.add_node("understand", nodes.understand)
    g.add_node("ground", nodes.ground)
    g.add_node("ask_clarify", nodes.ask_clarify)
    g.add_node("reason", nodes.reason)
    g.add_node("rescue", nodes.rescue)
    g.add_node("confirm", nodes.confirm)
    g.add_node("plan", nodes.ahead("plan", nodes.plan))
    g.add_node("write_sql", nodes.ahead("write_sql", nodes.write_sql))
    g.add_node("check_sql", nodes.ahead("check_sql", nodes.check_sql))
    g.add_node("run_query", nodes.run_query)
    g.add_node("analyze", nodes.analyze)
    g.add_node("finish", nodes.finish)

    g.add_edge(START, "guard")  # guardrails first: a blocked message goes straight to finish
    g.add_conditional_edges("guard", nodes.route_after_guard, ["resolve", "finish"])
    g.add_edge("resolve", "ground")
    g.add_edge("ground", "understand")
    g.add_conditional_edges("understand", nodes.route_after_understand,
                            ["finish", "ask_clarify", "reason", "confirm", "plan"])
    g.add_conditional_edges("reason", nodes.route_after_reason, ["ask_clarify", "confirm", "plan"])
    g.add_conditional_edges("ask_clarify", nodes.route_after_clarify, ["ground", "plan"])
    g.add_conditional_edges("confirm", nodes.route_after_confirm, ["plan", "ground"])
    g.add_conditional_edges("plan", nodes.route_after_plan, ["ask_clarify", "write_sql"])
    g.add_conditional_edges("rescue", nodes.route_after_rescue, ["ask_clarify", "analyze", "finish"])
    g.add_conditional_edges("write_sql", lambda s: "finish" if s.get("error_kind") == "fatal" else "check_sql",
                            ["check_sql", "finish"])
    g.add_conditional_edges("check_sql", nodes.route_after_check, ["run_query", "write_sql", "rescue", "finish"])
    g.add_conditional_edges("run_query", nodes.route_after_run, ["analyze", "write_sql", "rescue", "finish"])
    g.add_edge("analyze", "finish")
    g.add_edge("finish", END)
    return g


# Each clarify/repair loop is a few super-steps; this bounds any runaway loop.
RECURSION_LIMIT = 100


@lru_cache
def get_chat_graph():
    """Compiled graph with a persistent SQLite checkpointer (interactive chat)."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    s = get_settings()
    path = s._resolve(s.graph_checkpoint_db)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    return build_graph().compile(checkpointer=SqliteSaver(conn))


@lru_cache
def get_auto_graph():
    """Compiled graph without a checkpointer — never pauses (mode='auto')."""
    return build_graph().compile()


def thread_config(username: str, session_id: str) -> dict:
    return {"configurable": {"thread_id": f"{username}:{session_id}"},
            "recursion_limit": RECURSION_LIMIT}


def new_turn_input(question: str, role: str, username: str, session_id: str,
                   mode: str = "interactive", today: str | None = None) -> dict:
    return {**TURN_DEFAULTS, "question": question, "role": role, "username": username,
            "session_id": session_id, "mode": mode, "today": today}


def pending_interrupt(graph, config: dict) -> dict | None:
    """The payload of the pause this thread is waiting on, if any."""
    state = graph.get_state(config)
    if state.next and state.interrupts:
        return state.interrupts[0].value
    return None


def _pause_text(payload: dict) -> str:
    """Plain-text version of a pause, for conversation history."""
    if payload.get("type") == "confirm":
        return f"I understood: {payload.get('restatement', '')} Is that right?"
    qs = "; ".join(
        f"{q['question']} ({' / '.join(q.get('options') or [])})" for q in payload.get("questions") or []
    )
    return f"{payload.get('message') or 'A few questions:'} {qs}".strip()


def stream_turn(*, username: str, role: str, session_id: str | None,
                message: str | None = None, resume: Any = None,
                today: str | None = None) -> Iterator[tuple[str, dict]]:
    """Run (or resume) one turn, yielding (event, data) pairs for the UI:

      ("session", {session_id})            first, always
      ("step", {id, label, status, ...})   progress of each step
      ("clarify", {...}) / ("confirm", {...})   the turn paused for the user
      ("result", {...})                    the turn finished
      ("error", {message})                 unexpected failure
    """
    graph = get_chat_graph()
    session_id = session_id or str(uuid.uuid4())
    config = thread_config(username, session_id)
    yield "session", {"session_id": session_id}

    thread_id = config["configurable"]["thread_id"]
    if resume is not None:
        if pending_interrupt(graph, config) is None:
            yield "error", {"message": "There is nothing waiting for an answer in this session."}
            return
        hit = _guard_resume(resume)
        if hit is not None:  # free text in a reply passes the same guardrails as a message
            logger.warning("guardrails: %s (%s) blocked a reply from %s (%s)", hit.rule, hit.reason, username, role)
            yield "error", {"message": hit.message, "guard": hit.rule}
            return
        # Role always comes from the CURRENT token, not the stored state.
        inp: Any = Command(resume=resume, update={"role": role})
        scope = llm_cache.scope_for(thread_id) or llm_cache.new_turn(thread_id)
    else:
        speculate.cancel(thread_id)  # a new message: drop work done ahead
        # Asked again in this session (often doubt about the first answer): fresh replies.
        scope = llm_cache.new_turn(thread_id, bypass=_asked_before(graph, config, message or ""))
        inp = new_turn_input(message or "", role, username, session_id, today=today)
        # A new message while a turn is paused (the user typed instead of using
        # the form): keep the paused exchange in history so a reply like "by
        # active links" is understood in context.
        pending = pending_interrupt(graph, config)
        if pending is not None:
            values = graph.get_state(config).values
            inp["history"] = (list(values.get("history") or []) + [
                {"role": "user", "content": values.get("question", "")},
                {"role": "assistant", "content": _pause_text(pending)},
            ])[-20:]

    paused = False
    token = llm_cache.activate(scope)
    try:
        for mode, chunk in graph.stream(inp, config, stream_mode=["custom", "updates"]):
            if mode == "custom":
                yield "step", chunk
            elif mode == "updates" and "__interrupt__" in chunk:
                payload = plain_all(dict(chunk["__interrupt__"][0].value), frozenset({"type"}))
                paused = True
                yield payload.get("type", "clarify"), payload
    except BaseException:
        llm_cache.finish_turn(thread_id, answered=False)
        raise
    finally:
        llm_cache.deactivate(token)
    if not paused:
        result = graph.get_state(config).values.get("result") or {}
        llm_cache.finish_turn(thread_id, answered=result.get("action") == "answer")
        yield "result", plain_result(result)


def _guard_resume(resume: Any):
    """Guardrails on every free-text field of a reply (answers, note, correction)."""
    from app import guardrails

    texts: list[str] = []
    if isinstance(resume, dict):
        texts += [str(resume.get(k) or "") for k in ("note", "correction", "message", "answer")]
        for a in resume.get("answers") or []:
            if isinstance(a, dict):
                texts.append(str(a.get("answer") or ""))
    elif isinstance(resume, str):
        texts.append(resume)
    for t in texts:
        hit = guardrails.check_input(t)
        if hit is not None:
            return hit
    return None


def _asked_before(graph, config, message: str) -> bool:
    norm = lambda t: " ".join(str(t or "").lower().split())  # noqa: E731
    if not norm(message):
        return False
    try:
        values = graph.get_state(config).values or {}
    except Exception:  # noqa: BLE001
        return False
    earlier = [values.get("question")] + [h.get("content") for h in values.get("history") or []
                                          if isinstance(h, dict) and h.get("role") == "user"]
    return norm(message) in {norm(q) for q in earlier if q}


def run_auto(question: str, role: str, today: str | None = None) -> dict:
    """Run a question end-to-end with no pauses; returns the final result dict."""
    state = get_auto_graph().invoke(
        new_turn_input(question, role, "auto", "auto", mode="auto", today=today),
        {"recursion_limit": RECURSION_LIMIT},
    )
    return state.get("result") or {}

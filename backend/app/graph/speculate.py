"""Work ahead while the user reads the confirmation card (PRECOMPUTE_ON_CONFIRM).

The confirm step pauses the turn ("Did I understand correctly?") and the model
sits idle while the official reads. The steps after a "yes" — plan, write_sql,
check_sql (and their repair loop) — depend only on the state the card shows. So
when the card appears they start in a background thread, on a copy of that state
with confirmed=True, running the SAME node functions with the SAME routing.

After the click, each of those graph nodes first asks `take()` for the next
recorded step. It is used only if:
  * it is the same node the graph is about to run, and
  * the state the graph hands that node is byte-for-byte the state the
    speculative run gave it (sha256 of the whole state).
Then its progress events are replayed and its state update returned. Anything
else (the user corrected the card, a different role, a new message, an error in
the background run) discards the speculation and the node runs live — exactly
what happens with the feature off. So the answer is produced by the same steps
on the same inputs; only the timing changes.

Scope and safety:
  * keyed by the LangGraph thread id (user + session), and by the state hash, so
    nothing is shared between users or sessions;
  * in-process memory only; with several server workers a resume that lands on
    another worker simply runs live;
  * nothing is executed on BigQuery except the checks' dry runs and data probes
    (the query itself runs only after the click);
  * stops at the first step that is not plan / write_sql / check_sql (run_query,
    a late question, rescue, finish).
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

SPEC_NODES = ("plan", "write_sql", "check_sql")
MAX_STEPS = 12          # plan + up to several write/check rounds
TTL_SECONDS = 30 * 60   # an unanswered card's work is dropped after this
WAIT_SECONDS = 600      # longest a node waits for the background run

# Progress events emitted inside the background run are captured here instead
# of being streamed (there is no stream while the turn is paused).
_CAPTURE: contextvars.ContextVar[list | None] = contextvars.ContextVar("speculate_capture", default=None)

_lock = threading.Lock()
_store: dict[str, "_Spec"] = {}


def capture() -> list | None:
    return _CAPTURE.get()


def state_key(state: dict) -> str:
    return hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()


class _Spec:
    def __init__(self, thread_id: str, start_key: str):
        self.thread_id = thread_id
        self.start_key = start_key
        self.records: list[tuple[str, str, dict, list]] = []  # (node, input key, update, events)
        self.done = False
        self.cancelled = False
        self.consumed = 0
        self.created = time.time()
        self.cond = threading.Condition()

    def cancel(self) -> None:
        with self.cond:
            self.cancelled = True
            self.cond.notify_all()


def _evict() -> None:
    now = time.time()
    for tid in [t for t, s in _store.items() if now - s.created > TTL_SECONDS]:
        _store.pop(tid).cancel()


def start(thread_id: str | None, state: dict, nodes: dict[str, Callable], routes: dict[str, Callable],
          context: Callable[[], Any] | None = None) -> None:
    """Begin the background run for `state` + confirmed=True (no-op if the same
    one is already running — the confirm node re-executes when the turn resumes)."""
    if not thread_id:
        return
    spec_state = {**state, "confirmed": True}
    key = state_key(spec_state)
    with _lock:
        _evict()
        cur = _store.get(thread_id)
        if cur is not None and cur.start_key == key and not cur.cancelled:
            return
        if cur is not None:
            cur.cancel()
        spec = _Spec(thread_id, key)
        _store[thread_id] = spec
    threading.Thread(target=_run, args=(spec, spec_state, nodes, routes, context),
                     name="speculate", daemon=True).start()


def _run(spec: _Spec, state: dict, nodes: dict[str, Callable], routes: dict[str, Callable],
         context: Callable[[], Any] | None) -> None:
    node = "plan"
    st = dict(state)
    try:
        if context is not None:
            context()  # e.g. attach the turn's LLM-cache scope to this thread
        while node in SPEC_NODES and len(spec.records) < MAX_STEPS:
            if spec.cancelled:
                return
            in_key = state_key(st)
            events: list = []
            token = _CAPTURE.set(events)
            try:
                update = nodes[node](st) or {}
            finally:
                _CAPTURE.reset(token)
            with spec.cond:
                if spec.cancelled:
                    return
                spec.records.append((node, in_key, update, events))
                spec.cond.notify_all()
            st = {**st, **update}
            node = routes[node](st)
        logger.info("speculation ready: %s", " → ".join(r[0] for r in spec.records))
    except Exception:  # noqa: BLE001 - a background failure just means "run live"
        logger.warning("speculative run failed; the steps will run live", exc_info=True)
    finally:
        with spec.cond:
            spec.done = True
            spec.cond.notify_all()


def take(thread_id: str | None, node: str, state: dict) -> tuple[dict, list] | None:
    """The recorded (update, events) for `node` if it was computed from exactly
    this state; otherwise None (and the speculation is dropped)."""
    if not thread_id:
        return None
    with _lock:
        spec = _store.get(thread_id)
    if spec is None or spec.cancelled:
        return None
    key = state_key(state)
    deadline = time.time() + WAIT_SECONDS
    with spec.cond:
        while (len(spec.records) <= spec.consumed and not spec.done and not spec.cancelled
               and time.time() < deadline):
            spec.cond.wait(timeout=0.5)
        if spec.cancelled or len(spec.records) <= spec.consumed:
            hit, why = None, ("cancelled" if spec.cancelled else "background run stopped before this step")
        else:
            rnode, in_key, update, events = spec.records[spec.consumed]
            hit = (update, events) if (rnode == node and in_key == key) else None
            why = ("" if hit else f"recorded {rnode}, graph wants {node}" if rnode != node
                   else "state differs from the one the work was done for")
            if hit:
                spec.consumed += 1
    if hit is None:
        logger.info("work ahead not used for %s (%s): running live", node, why)
        cancel(thread_id)
        return None
    logger.info("work ahead used for %s (step %d)", node, spec.consumed)
    if spec.done and spec.consumed >= len(spec.records):
        with _lock:
            if _store.get(thread_id) is spec:
                _store.pop(thread_id)
    return hit


def cancel(thread_id: str | None) -> None:
    if not thread_id:
        return
    with _lock:
        spec = _store.pop(thread_id, None)
    if spec is not None:
        spec.cancel()


def pending(thread_id: str) -> bool:
    """For tests: is there a speculation for this thread?"""
    with _lock:
        return thread_id in _store

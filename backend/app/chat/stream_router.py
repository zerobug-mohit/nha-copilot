"""Streaming chat endpoint (LangGraph pipeline) — Server-Sent Events.

POST /chat/stream
  {"message": "...", "session_id": "..."}               start a new turn
  {"resume": {...},  "session_id": "..."}               answer a pause:
      clarify → {"answers": [{"question","answer"}], "note": "..."}
      confirm → {"confirmed": true} | {"confirmed": false, "correction": "..."}

Response: text/event-stream with events  session | step | clarify | confirm |
result | error | done.  A ": ping" comment is sent every 15 s so proxies don't
drop the connection during a slow model call.

Reverse-proxy note (nginx): this endpoint must not be buffered —
`proxy_buffering off;` (the X-Accel-Buffering header below asks for it too).
"""

import json
import logging
import queue
import threading
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.auth.jwt import CurrentUser, get_current_user
from app.graph.builder import get_chat_graph, pending_interrupt, stream_turn, thread_config
from app.rate_limit import limiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])

KEEPALIVE_SECONDS = 15
_DONE = object()


class StreamRequest(BaseModel):
    message: Optional[str] = None
    session_id: Optional[str] = None
    resume: Optional[Any] = None


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


@router.post("/stream")
@limiter.limit("60/minute")
def chat_stream(
    request: Request,
    body: StreamRequest = Body(...),
    user: CurrentUser = Depends(get_current_user),
):
    q: queue.Queue = queue.Queue()

    def worker() -> None:
        try:
            for event, data in stream_turn(
                username=user.username, role=user.role, session_id=body.session_id,
                message=body.message, resume=body.resume,
            ):
                q.put((event, data))
        except Exception as exc:  # noqa: BLE001
            logger.exception("chat stream failed")
            # Guardrail G10: no internals (stack traces, server errors) reach the user.
            q.put(("error", {"message": "Something went wrong while answering. Please try again."}))
        finally:
            q.put(_DONE)

    if not (body.message or "").strip() and body.resume is None:
        def bad():
            yield _sse("error", {"message": "Send a message or a resume payload."})
            yield _sse("done", {})
        return StreamingResponse(bad(), media_type="text/event-stream")

    threading.Thread(target=worker, daemon=True).start()

    def gen():
        while True:
            try:
                item = q.get(timeout=KEEPALIVE_SECONDS)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is _DONE:
                break
            yield _sse(*item)
        yield _sse("done", {})

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/stream/session/{session_id}")
def stream_session(session_id: str, user: CurrentUser = Depends(get_current_user)):
    """History + any pending pause for a graph session (e.g. after a page reload)."""
    graph = get_chat_graph()
    config = thread_config(user.username, session_id)
    values = graph.get_state(config).values or {}
    return {
        "session_id": session_id,
        "history": values.get("history") or [],
        "session_context": values.get("session_context") or {},
        "pending": pending_interrupt(graph, config),
    }

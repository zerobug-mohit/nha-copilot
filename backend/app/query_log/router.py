"""Admin-only query log endpoint (§5)."""

from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.jwt import CurrentUser, get_current_user, require_admin
from app.query_log.logger import fetch_feedback, fetch_logs, save_feedback
from app.rate_limit import limiter

router = APIRouter(tags=["admin"])


@router.get("/query-log")
def query_log(limit: int = 200, _: CurrentUser = Depends(require_admin)):
    return {"logs": fetch_logs(limit=limit)}


class FeedbackIn(BaseModel):
    query_id: str = Field(min_length=1, max_length=64)
    rating: Literal["up", "down"]
    reason: Optional[str] = Field(default=None, max_length=500)


@router.post("/feedback")
@limiter.limit("60/minute")
def feedback(request: Request, body: FeedbackIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    """👍/👎 on an answer. Stored after the fact; never touches how answers are made."""
    reason = (body.reason or "").strip() or None
    if not save_feedback(query_id=body.query_id, user_id=user.username, user_role=user.role,
                         rating=body.rating, reason=reason):
        raise HTTPException(status_code=404, detail="Answer not found.")
    return {"ok": True}


@router.get("/feedback")
def feedback_log(limit: int = 200, _: CurrentUser = Depends(require_admin)):
    return {"feedback": fetch_feedback(limit=limit)}

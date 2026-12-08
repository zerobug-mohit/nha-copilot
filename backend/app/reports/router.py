"""Report Builder API (/reports/*). Experimental: see docs/report-builder.md.

Every number is computed on the server from the catalogue (or a saved custom
metric) with the user's own role; exports recompute from the report spec.
"""
import logging
from datetime import date, timedelta
from typing import List, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth.jwt import CurrentUser, get_current_user
from app.rate_limit import limiter
from app.reports import export as X
from app.reports.catalogue import BY_ID, CATEGORIES, FIXED_REPORT, METRICS
from app.reports.compute import BlockError, allowed_for, compute_block, metric_meta
from app.reports.facts import period_label
from app.reports.narrate import analyse_block, summarise

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/reports", tags=["reports"])


class BlockIn(BaseModel):
    metric: str = Field(min_length=1, max_length=64)
    start: date
    end: date
    state_code: Optional[int] = None
    chart: Optional[str] = Field(default=None, max_length=16)


class SummaryIn(BaseModel):
    blocks: List[BlockIn] = Field(max_length=40)


class FixedIn(BaseModel):
    kind: Literal["weekly", "monthly"]
    start: Optional[date] = None
    end: Optional[date] = None
    state_code: Optional[int] = None


class ExportIn(BaseModel):
    format: Literal["pdf", "docx"]
    title: str = Field(default="ABDM Report", max_length=120)
    blocks: List[BlockIn] = Field(min_length=1, max_length=40)
    include_summary: bool = True


def _data_window() -> tuple[date, date]:
    from app.semantic.time_resolver import data_bounds

    return data_bounds()


def _last_full_month(hi: date) -> tuple[date, date]:
    """The latest calendar month the data covers completely (hi = last data day)."""
    if (hi + timedelta(days=1)).day == 1:  # hi is a month's last day
        return hi.replace(day=1), hi + timedelta(days=1)
    end = hi.replace(day=1)
    return (end - timedelta(days=1)).replace(day=1), end


def _last_full_week(hi: date) -> tuple[date, date]:
    end = hi + timedelta(days=1) - timedelta(days=(hi + timedelta(days=1)).weekday())  # Monday on/before hi+1
    return end - timedelta(days=7), end


def _place_name(code: Optional[int]) -> str:
    if code is None:
        return "All India"
    from app.reports.compute import _place

    return _place(code) or "All India"


def _compute(b: BlockIn, role: str) -> dict:
    try:
        return compute_block(b.metric, b.start, b.end, b.state_code, role)
    except BlockError as e:
        m = BY_ID.get(b.metric)
        return {"metric": metric_meta(m) if m else {"title": b.metric, "shape": "value", "charts": ["tile"],
                                                    "explainer": "", "unit": "count", "measure": ""},
                "error": str(e), "period_label": period_label(b.start, b.end), "place": _place_name(b.state_code)}


@router.get("/catalogue")
def catalogue(user: CurrentUser = Depends(get_current_user)):
    lo, hi = _data_window()
    ms, me = _last_full_month(hi)
    ws, we = _last_full_week(hi)
    try:
        from app.semantic.geography import get_geography

        g = get_geography()
        g.load()
        states = sorted(({"code": c, "name": n} for c, n in g._state_name_by_code.items()), key=lambda s: s["name"])
    except Exception:  # noqa: BLE001
        states = []
    return {
        "categories": [{"name": c, "metrics": [metric_meta(m) for m in METRICS
                                               if m.category == c and allowed_for(m, user.role)]}
                       for c in CATEGORIES],
        "data_window": {"from": lo.isoformat(), "to": hi.isoformat()},
        "default_period": {"start": ms.isoformat(), "end": me.isoformat()},
        "periods": {"monthly": {"start": ms.isoformat(), "end": me.isoformat()},
                    "weekly": {"start": ws.isoformat(), "end": we.isoformat()}},
        "states": states,
    }


@router.post("/block")
@limiter.limit("120/minute")
def block(request: Request, body: BlockIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    return _compute(body, user.role)


@router.post("/analysis")
@limiter.limit("60/minute")
def analysis(request: Request, body: BlockIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    b = _compute(body, user.role)
    return analyse_block(b) if not b.get("error") else {"text": "", "source": "code"}


@router.post("/summary")
@limiter.limit("30/minute")
def summary(request: Request, body: SummaryIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    blocks = [_compute(b, user.role) for b in body.blocks]
    label = blocks[0].get("period_label", "") if blocks else ""
    return summarise(label, blocks)


@router.post("/fixed")
def fixed(body: FixedIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    _, hi = _data_window()
    start, end = body.start, body.end
    if not (start and end):
        start, end = _last_full_month(hi) if body.kind == "monthly" else _last_full_week(hi)
    if end <= start:
        raise HTTPException(status_code=400, detail="The end date must be after the start date.")
    title = f"ABDM {'Monthly' if body.kind == 'monthly' else 'Weekly'} Report"
    return {"title": title, "start": start.isoformat(), "end": end.isoformat(), "state_code": body.state_code,
            "blocks": [{"metric": m, "chart": c} for m, c in FIXED_REPORT
                       if m in BY_ID and allowed_for(BY_ID[m], user.role)]}


@router.post("/export")
@limiter.limit("20/minute")
def export(request: Request, body: ExportIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    items = []
    for b in body.blocks:
        blk = _compute(b, user.role)
        items.append({"block": blk, "chart": b.chart,
                      "analysis": analyse_block(blk) if not blk.get("error") else {}})
    first = body.blocks[0]
    report = {"title": body.title,
              "subtitle": f"{period_label(first.start, first.end)} · {_place_name(first.state_code)}",
              "generated": X.now_label(),
              "summary": summarise(period_label(first.start, first.end), [i["block"] for i in items])
              if body.include_summary else {},
              "blocks": items}
    data = X.to_pdf(report) if body.format == "pdf" else X.to_docx(report)
    name = "".join(c if c.isalnum() or c in " -_" else "" for c in body.title).strip().replace(" ", "_") or "report"
    mime = "application/pdf" if body.format == "pdf" else \
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    logger.info("report export %s (%d blocks) by %s", body.format, len(items), user.username)
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{name}.{body.format}"'})

"""'Next 100 rows' for a list answer cut at the guardrail cap (G3).

The browser asks for one more page of an answer it already has. The query is
the user's OWN answer from the query log, never SQL from the browser; only a
list query (no aggregation) can be paged; every page is at most
GUARD_MAX_LIST_ROWS rows and passes the same validator, guardrails and role
check as any answer; paging stops at GUARD_MAX_PAGED_ROWS rows in all. So the
guardrail holds (no bulk data) and the user can still read further, a page at a
time, and is told when the ceiling is reached.
"""
import logging
import sqlite3

import sqlglot
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlglot import exp

from app.auth.jwt import CurrentUser, get_current_user
from app.config import get_settings
from app.rate_limit import limiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])


class PageIn(BaseModel):
    query_id: str = Field(min_length=1, max_length=64)
    offset: int = Field(ge=1, le=100_000)


def _is_list(sql: str) -> bool:
    from app.guardrails import _aggregated

    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return False
    return isinstance(tree, exp.Select) and not _aggregated(tree)


@router.post("/page")
@limiter.limit("60/minute")
def next_page(request: Request, body: PageIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    from app.db.bigquery_client import get_bigquery_client
    from app.graph.nodes import _jsonable
    from app.guardrails import page_sql
    from app.query_log.logger import DB_PATH
    from app.sql_safety.rbac_filter import check_rbac
    from app.sql_safety.validator import validate_sql

    s = get_settings()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT user_id, generated_sql, execution_status FROM query_log WHERE query_id = ?",
                           (body.query_id,)).fetchone()
    if not row or row[0] != user.username:
        raise HTTPException(status_code=404, detail="Answer not found.")
    sql = row[1] or ""
    if row[2] != "success" or not sql or not _is_list(sql):
        raise HTTPException(status_code=400, detail="This answer cannot be paged.")
    size, ceiling = s.guard_max_list_rows, s.guard_max_paged_rows
    if body.offset >= ceiling:
        return {"rows": [], "columns": [], "offset": body.offset, "has_more": False, "limit_reached": True}
    size = min(size, ceiling - body.offset)
    nxt = page_sql(sql, body.offset, size)
    if not nxt or not validate_sql(nxt).ok or not check_rbac(nxt, user.role).allowed:
        raise HTTPException(status_code=400, detail="This answer cannot be paged.")
    res = get_bigquery_client().run_select(nxt, max_rows=size + 1)
    if not res.ok:
        raise HTTPException(status_code=502, detail="Could not load more rows. Please try again.")
    more = len(res.rows) > size
    rows = _jsonable(res.rows[:size])
    end = body.offset + len(rows)
    logger.info("guardrails: G3 page %d-%d served to %s", body.offset + 1, end, user.username)
    return {"rows": rows, "columns": res.columns, "offset": body.offset,
            "has_more": more and end < ceiling, "limit_reached": more and end >= ceiling}

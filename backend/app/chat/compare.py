"""Headline tile: "▲ 12% vs April 2026" for a single-number answer.

Runs AFTER the answer is shown (the browser asks for it), so the answer itself
is never slowed down, and it never changes the answer. It is offered only when
the comparison is certainly like-for-like; otherwise the tile shows just the
number. All of these must hold:

  * the answer's period is whole calendar months (e.g. "May 2026", "last month");
  * the data covers BOTH that period and the same length just before it, for
    every date column of every table the query reads (no partial months);
  * the query's only date logic is that period's own date literals — no other
    dates, years, EXTRACT, DATE_TRUNC, INTERVAL, CURRENT_DATE …;
  * the previous-period query is the same query with only those literals moved,
    and it passes the same safety, guardrail and role checks as any answer;
  * both results are one row with one number.

The SQL comes from the query log entry of the user's OWN answer — never from
the browser.
"""

import json
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta

import sqlglot
from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlglot import exp

from app.auth.jwt import CurrentUser, get_current_user
from app.config import get_settings
from app.rate_limit import limiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")
_DATE_LOGIC = re.compile(r"\b(extract|date_trunc|timestamp_trunc|datetime_trunc|format_date|format_timestamp|"
                         r"current_date|current_timestamp|current_datetime|date_sub|date_add|date_diff|"
                         r"timestamp_sub|timestamp_add|interval|last_day|generate_date_array|parse_date)\b", re.I)
_YEAR_NUM = re.compile(r"(?<![\d'-])(19|20)\d{2}(?![\d'-])")


def _d(s: str) -> date:
    return datetime.fromisoformat(str(s)[:10]).date()


def _whole_months(start: date, end: date) -> int | None:
    if start.day != 1 or end.day != 1 or end <= start:
        return None
    n = (end.year - start.year) * 12 + end.month - start.month
    return n if 1 <= n <= 12 else None


def _label(start: date, end: date) -> str:
    last = end - timedelta(days=1)
    if (start.year, start.month) == (last.year, last.month):
        return f"{start:%B %Y}"
    return f"{start:%b %Y} – {last:%b %Y}"


def _tables_in(tree: exp.Expression) -> set[str]:
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {(t.name or "").lower() for t in tree.find_all(exp.Table) if (t.name or "").lower() not in ctes}


def _covered(tables: set[str], lo: date, hi_excl: date) -> bool:
    """Every date column of every table in the query has data for [lo, hi_excl)."""
    from app.semantic.profile import get_profile

    by_name = {v.lower(): k for k, v in get_settings().table_map.items()}
    prof = get_profile().get("tables") or {}
    for name in tables:
        key = by_name.get(name)
        if key is None:
            return False
        for first, last in (prof.get(key, {}).get("dates") or {}).values():
            if _d(first) > lo or _d(last) < hi_excl - timedelta(days=1):
                return False
    return True


def previous_period_sql(sql: str, period: dict | None) -> tuple[str, str] | None:
    """(previous-period SQL, its label), or None when the comparison would not
    be certainly like-for-like."""
    if not period or not period.get("start") or not period.get("end"):
        return None
    start, end = _d(period["start"]), _d(period["end"])
    months = _whole_months(start, end)
    if not months or _DATE_LOGIC.search(sql):
        return None
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return None
    p_start, p_end = start - relativedelta(months=months), start
    moves = {start.isoformat(): p_start.isoformat(), end.isoformat(): p_end.isoformat(),
             (end - timedelta(days=1)).isoformat(): (p_end - timedelta(days=1)).isoformat()}
    found: set[str] = set()
    for lit in list(tree.find_all(exp.Literal)):
        if lit.is_string and _ISO.match(lit.this):
            day = lit.this[:10]
            if day not in moves:
                return None  # some other date in the query: not a simple period filter
            found.add(day)
            lit.set("this", moves[day] + lit.this[10:])
        elif not lit.is_string and _YEAR_NUM.fullmatch(lit.this or ""):
            return None  # a bare year number (e.g. = 2026) would not move
    if start.isoformat() not in found or not ({end.isoformat(), (end - timedelta(days=1)).isoformat()} & found):
        return None  # the period is not filtered by its own dates
    if not _covered(_tables_in(tree), p_start, end):
        return None
    return tree.sql(dialect="bigquery"), _label(p_start, p_end)


def _single_number(rows: list[dict]) -> float | None:
    if len(rows) != 1 or len(rows[0]) != 1:
        return None
    v = next(iter(rows[0].values()))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class CompareIn(BaseModel):
    query_id: str = Field(min_length=1, max_length=64)


@router.post("/compare")
@limiter.limit("60/minute")
def compare(request: Request, body: CompareIn = Body(...), user: CurrentUser = Depends(get_current_user)):
    from app.db.bigquery_client import get_bigquery_client
    from app.guardrails import cap_rows
    from app.query_log.logger import DB_PATH
    from app.sql_safety.rbac_filter import check_rbac
    from app.sql_safety.validator import validate_sql

    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT user_id, generated_sql, resolved_period, execution_status FROM query_log "
                           "WHERE query_id = ?", (body.query_id,)).fetchone()
    if not row or row[0] != user.username:
        raise HTTPException(status_code=404, detail="Answer not found.")
    sql, period_json = (row[1] or "") if row[3] == "success" else "", row[2]
    none = {"available": False}
    try:
        period = json.loads(period_json) if period_json else None
    except ValueError:
        return none
    made = previous_period_sql(sql, period) if sql else None
    if not made:
        return none
    prev_sql, label = made
    if (not validate_sql(prev_sql).ok or not check_rbac(prev_sql, user.role).allowed
            or cap_rows(prev_sql)[1] is not None):
        return none
    bq = get_bigquery_client()
    cur, prev = bq.run_select(sql, max_rows=2), bq.run_select(prev_sql, max_rows=2)
    if not cur.ok or not prev.ok:
        return none
    a, b = _single_number(cur.rows), _single_number(prev.rows)
    if a is None or b is None:
        return none
    change = None if b == 0 else round((a - b) / abs(b) * 100, 1)
    return {"available": True, "previous_value": b, "previous_label": label, "change_pct": change,
            "current_value": a}

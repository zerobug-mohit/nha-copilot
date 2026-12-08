"""Compute one report block: SQL from the catalogue → guardrails → BigQuery → facts.

Every query passes the validator (read-only, ABDM tables only) and the role
check for the requesting user, exactly like a chat answer. Results are cached
in memory for a short while, so the analysis call and exports reuse the same
numbers without querying again.
"""
from __future__ import annotations

import decimal
import logging
import threading
import time
from datetime import date

from app.config import get_settings
from app.reports import facts as F
from app.reports.catalogue import BY_ID, Metric, Params
from app.sql_safety.rbac_filter import ROLE_LEVELS

logger = logging.getLogger(__name__)
_CACHE_TTL = 15 * 60
_cache: dict[tuple, tuple[float, dict]] = {}
_lock = threading.Lock()


class BlockError(Exception):
    pass


def metric_meta(m: Metric) -> dict:
    return {"id": m.id, "category": m.category, "title": m.title, "explainer": m.explainer, "shape": m.shape,
            "unit": m.unit, "charts": list(m.charts), "measure": m.measure, "min_role": m.min_role,
            "period_bound": m.date_col is not None, "state_scoped": m.state_col is not None, "top_n": m.top_n,
            "additive": m.additive}


def allowed_for(m: Metric, role: str) -> bool:
    return ROLE_LEVELS.get(role, 0) >= ROLE_LEVELS.get(m.min_role, 0)


def _clean(rows: list[dict]) -> list[dict]:
    return [{k: (float(v) if isinstance(v, decimal.Decimal) else v) for k, v in r.items()} for r in rows]


def _place(state_code: int | None) -> str | None:
    if state_code is None:
        return None
    try:
        from app.semantic.geography import get_geography

        g = get_geography()
        g.load()
        return g._state_name_by_code.get(int(state_code)) or f"State code {state_code}"
    except Exception:  # noqa: BLE001
        return f"State code {state_code}"


def _run(m: Metric, p: Params, role: str) -> list[dict]:
    from app.db.bigquery_client import get_bigquery_client
    from app.sql_safety.rbac_filter import check_rbac
    from app.sql_safety.validator import validate_sql

    sql = m.sql(p)
    v = validate_sql(sql)
    if not v.ok:
        raise BlockError(f"Query refused: {v.reason}")
    rb = check_rbac(sql, role)
    if not rb.allowed:
        raise BlockError(rb.reason or "Outside your access level.")
    res = get_bigquery_client().run_select(sql, max_rows=get_settings().bq_max_result_rows)
    if not res.ok:
        raise BlockError("Could not load this metric from the data. Please try again.")
    rows = _clean(res.rows)
    return m.post(rows) if m.post else rows


def _missing_days(m: Metric, start: date, end: date) -> str | None:
    """'May 2026 has data for 30 of its 31 days', or None. Counted all-India: a
    quiet day in one small state is not a gap in the data."""
    from app.db.bigquery_client import get_bigquery_client

    col = f"DATE({m.date_col})" if (m.table, m.date_col) in {("linked_trend", "created_date"),
                                                           ("scan_share", "date_created")} else m.date_col
    want = (end - start).days
    sql = (f"SELECT COUNT(DISTINCT {col}) AS d FROM {get_settings().table_ref(m.table)} "
           f"WHERE {col} >= DATE '{start.isoformat()}' AND {col} < DATE '{end.isoformat()}'")
    key = ("days", m.table, m.date_col, start, end)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        have = hit[1]
    else:
        res = get_bigquery_client().run_select(sql)
        have = int((res.rows[0].get("d") or 0)) if res.ok and res.rows else want
        with _lock:
            _cache[key] = (now, have)
    if have >= want:
        return None
    return f"{F.period_label(start, end)} has data for {have} of its {want} days"


def _remember(key: tuple, now: float, block: dict) -> dict:
    with _lock:
        _cache[key] = (now, block)
        if len(_cache) > 500:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)
    return block


def _custom_block(metric_id: str, start: date, end: date, state_code: int | None, role: str,
                  user: str | None) -> dict:
    """A saved custom metric ("custom:<id>"): only its owner's, re-checked on every run."""
    from app.reports import custom, store

    try:
        mid = int(metric_id.split(":", 1)[1])
    except (IndexError, ValueError):
        raise BlockError("Unknown metric.") from None
    rec = store.get_metric(user, mid) if user else None
    if rec is None:
        raise BlockError("This saved metric was not found (it may have been deleted).")
    if end <= start:
        raise BlockError("The end date must be after the start date.")
    key = ("custom", user, mid, start, end, state_code is not None, ROLE_LEVELS.get(role, 0))
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]
    try:
        block = custom.compute(rec, start, end, state_code, role)
    except custom.CustomError as e:
        raise BlockError(str(e)) from None
    return _remember(key, now, block)


def compute_block(metric_id: str, start: date, end: date, state_code: int | None, role: str,
                  user: str | None = None) -> dict:
    if metric_id.startswith("custom:"):
        return _custom_block(metric_id, start, end, state_code, role, user)
    m = BY_ID.get(metric_id)
    if m is None:
        raise BlockError("Unknown metric.")
    if not allowed_for(m, role):
        raise BlockError(f"{m.title} needs {m.min_role.replace('_', ' ')} access.")
    if m.id == "abha_by_district" and state_code is None:
        raise BlockError("Choose a state for this metric (it shows the districts of one state).")
    if end <= start:
        raise BlockError("The end date must be after the start date.")
    scoped = state_code if m.state_col else None
    key = (m.id, start, end, scoped, ROLE_LEVELS.get(role, 0))
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    grain = F.auto_grain(start, end)
    p = Params(start, end, scoped, grain)
    cov = F.coverage(m, start, end)
    label = F.period_label(start, end) if m.date_col else "Current"
    block: dict = {"metric": metric_meta(m), "start": start.isoformat(), "end": end.isoformat(),
                   "state_code": scoped, "place": _place(scoped), "period_label": label, "coverage": cov,
                   "grain": grain if m.shape == "trend" else None}
    if state_code is not None and not m.state_col:
        block["coverage"] = {**cov, "note": (cov.get("note", "") + " Not available by state; showing all India.").strip()}
    rows = [] if cov.get("status") == "none" else _run(m, p, role)

    if m.shape == "value":
        value = F._num(rows[0].get("value")) if rows else 0.0
        prev = prev_label = None
        if m.date_col and cov.get("status") == "full":
            ps, pe = F.previous_period(start, end)
            if F.coverage(m, ps, pe).get("status") == "full":
                prow = _run(m, Params(ps, pe, scoped, grain), role)
                prev, prev_label = (F._num(prow[0].get("value")) if prow else 0.0), F.period_label(ps, pe)
                gaps = [g for g in (_missing_days(m, start, end), _missing_days(m, ps, pe)) if g]
                if gaps:
                    block["comparison_note"] = "Approximate comparison: " + "; ".join(gaps) + "."
            else:
                block["comparison_note"] = "The data does not cover the previous period, so no comparison is shown."
        block.update(columns=["value"], rows=[{"value": value}],
                     facts=F.value_facts(m, value, prev, label, prev_label))
        if block.get("comparison_note", "").startswith("Approximate"):
            block["facts"]["comparison_caution"] = block["comparison_note"]
    else:
        cols = list(rows[0].keys()) if rows else ([("period" if m.shape == "trend" else "label"), "value"])
        label_col = cols[0]
        block.update(columns=cols, rows=rows,
                     facts=(F.trend_facts(m, rows, start, end, grain, cov) if m.shape == "trend"
                            else F.breakdown_facts(m, rows, label_col)))
    return _remember(key, now, block)

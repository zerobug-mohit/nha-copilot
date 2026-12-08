"""Facts for a report block, computed in code (never by the model).

The analysis on each block is written from these facts only, and every number
it states is checked against them (narrate.py). Periods, data coverage and the
previous period for comparisons are decided here too.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from dateutil.relativedelta import relativedelta

from app.reports.catalogue import Metric


# --------------------------------------------------------------------------- formatting (Indian)
def indian(n: float, decimals: int = 0) -> str:
    neg = n < 0
    n = abs(n)
    whole = int(n)
    frac = f"{n - whole:.{decimals}f}"[1:] if decimals else ""
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if neg else "") + s + frac


def short(n: float) -> str:
    a = abs(n)
    if a >= 1e7:
        return f"{n / 1e7:.1f} crore".replace(".0 ", " ")
    if a >= 1e5:
        return f"{n / 1e5:.1f} lakh".replace(".0 ", " ")
    return indian(n)


def display(value: float, unit: str) -> str:
    if unit == "percent":
        return f"{value:.1f}%"
    if unit == "rupees":
        return "₹" + indian(value, 2 if value < 1e5 else 0)
    return indian(value)


# --------------------------------------------------------------------------- periods
def auto_grain(start: date, end: date) -> str:
    days = (end - start).days
    return "day" if days <= 31 else "week" if days <= 120 else "month"


def previous_period(start: date, end: date) -> tuple[date, date]:
    """Whole calendar months compare with the same number of months before;
    any other window with the same number of days just before it."""
    if start.day == 1 and end.day == 1:
        months = (end.year - start.year) * 12 + end.month - start.month
        if months >= 1:
            return start - relativedelta(months=months), start
    return start - (end - start), start


def period_label(start: date, end: date) -> str:
    last = end - timedelta(days=1)
    if start.day == 1 and end.day == 1:
        months = (end.year - start.year) * 12 + end.month - start.month
        if months == 1:
            return f"{start:%B %Y}"
        return f"{start:%b %Y} – {last:%b %Y}"
    if start == last:
        return f"{start:%d %b %Y}"
    return f"{start:%d %b %Y} – {last:%d %b %Y}"


def _d(v) -> date:
    return datetime.fromisoformat(str(v)[:10]).date()


def table_bounds(metric: Metric) -> tuple[date, date] | None:
    """(first, last) dates in the data for the metric's date column, from the profile."""
    if not metric.date_col:
        return None
    from app.semantic.profile import get_profile

    dates = ((get_profile().get("tables") or {}).get(metric.table) or {}).get("dates") or {}
    rng = dates.get(metric.date_col)
    return (_d(rng[0]), _d(rng[1])) if rng else None


def coverage(metric: Metric, start: date, end: date) -> dict:
    """How much of [start, end) the metric's data covers: full / partial / none."""
    if not metric.date_col:
        return {"status": "current", "note": "Current state; not limited to the report period."}
    b = table_bounds(metric)
    if not b:
        return {"status": "unknown", "note": ""}
    lo, hi = b
    last = end - timedelta(days=1)
    if last < lo or start > hi:
        return {"status": "none", "data_from": lo.isoformat(), "data_to": hi.isoformat(),
                "note": f"No data in this period: this data runs from {lo:%d %b %Y} to {hi:%d %b %Y}."}
    if start < lo or last > hi:
        a, z = max(start, lo), min(last, hi)
        return {"status": "partial", "data_from": lo.isoformat(), "data_to": hi.isoformat(),
                "note": f"The data covers only {a:%d %b %Y} – {z:%d %b %Y} of this period."}
    return {"status": "full", "data_from": lo.isoformat(), "data_to": hi.isoformat(), "note": ""}


# --------------------------------------------------------------------------- facts
def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def value_facts(metric: Metric, value: float, prev: float | None, label: str, prev_label: str | None) -> dict:
    f: dict = {"value": round(value, 2), "value_display": display(value, metric.unit)}
    if metric.unit == "count" and value >= 1e5:
        f["value_short"] = short(value)
    if prev is not None:
        f["previous_value"] = round(prev, 2)
        f["previous_display"] = display(prev, metric.unit)
        f["previous_period"] = prev_label
        if metric.unit == "percent":
            f["change_points"] = round(value - prev, 1)
            f["change_display"] = f"{abs(value - prev):.1f} percentage points"
        else:
            f["change_display"] = display(abs(value - prev), metric.unit)
            if prev:
                pct = (value - prev) / abs(prev) * 100
                f["change_pct"] = round(pct, 1)
                f["change_pct_display"] = f"{abs(pct):.1f}%"
        f["direction"] = "up" if value > prev else "down" if value < prev else "unchanged"
    return f


def trend_facts(metric: Metric, rows: list[dict], start: date, end: date, grain: str, cov: dict,
                partial: list[str] | None = None) -> dict:
    pts = [(str(r.get("period")), _num(r.get("value"))) for r in rows]
    if not pts:
        return {"number_of_periods": 0}
    total = sum(v for _, v in pts)
    def pt(p: tuple[str, float]) -> dict:
        d = {"period": p[0], "display": display(p[1], metric.unit)}
        if metric.unit == "count" and p[1] >= 1e5:
            d["short"] = short(p[1])
        return d

    f = {"number_of_periods": len(pts), "grain": grain, "first": pt(pts[0]), "last": pt(pts[-1])}
    if metric.additive:
        f["total_display"] = display(total, metric.unit)
    if partial is not None:  # worked out by the caller (custom metrics: from their own buckets)
        if partial:
            f["partial_periods"] = list(dict.fromkeys(partial))
        return _trend_rank(f, pts, partial, grain, pt)
    # A bucket that is only partly inside the period (or the data) is not comparable.
    partial = []
    aligned_start = (grain == "day" or (grain == "month" and start.day == 1)
                     or (grain == "week" and start.weekday() == 0))
    aligned_end = (grain == "day" or (grain == "month" and end.day == 1)
                   or (grain == "week" and end.weekday() == 0))
    hi = _d(cov["data_to"]) if cov.get("data_to") else None
    if not aligned_start or (cov.get("data_from") and _d(cov["data_from"]) > start):
        partial.append(pts[0][0])
    if not aligned_end or (hi and hi < end - timedelta(days=1)):
        partial.append(pts[-1][0])
    if partial:
        f["partial_periods"] = list(dict.fromkeys(partial))
    return _trend_rank(f, pts, partial, grain, pt)


def _trend_rank(f: dict, pts: list[tuple[str, float]], partial: list[str], grain: str, pt) -> dict:
    full = [p for p in pts if p[0] not in partial]
    # Peak and lowest among complete periods only (a partial one is not comparable).
    ranked = full or pts
    f["peak"], f["lowest"] = pt(max(ranked, key=lambda x: x[1])), pt(min(ranked, key=lambda x: x[1]))
    # First-to-last change only between weeks or months: two single days are not a meaningful comparison.
    if grain in ("week", "month") and len(full) >= 2 and full[0][1]:
        ch = (full[-1][1] - full[0][1]) / full[0][1] * 100
        f["change_first_to_last_full"] = {"from": full[0][0], "to": full[-1][0],
                                          "change_pct_display": f"{abs(ch):.1f}%",
                                          "direction": "up" if ch > 0 else "down" if ch < 0 else "unchanged"}
    return f


def breakdown_facts(metric: Metric, rows: list[dict], label_col: str) -> dict:
    items = [(str(r.get(label_col)), _num(r.get("value"))) for r in rows]
    if not items:
        return {"number_of_categories": 0}
    total = sum(v for _, v in items)
    f: dict = {"number_of_categories": len(items)}
    if metric.additive:  # a total of averages or rates means nothing
        f["total_display"] = display(total, metric.unit)
    shares = metric.additive and metric.top_n is None and total > 0  # shares of a cut list would mislead
    if metric.top_n:
        f["note"] = f"Top {metric.top_n} only; the total is of the items shown."

    def item(lbl: str, v: float) -> dict:
        d = {"label": lbl, "display": display(v, metric.unit)}
        if metric.unit == "count" and v >= 1e5:
            d["short"] = short(v)
        if shares:
            d["share_display"] = f"{v / total * 100:.1f}%"
        return d

    f["top"] = [item(lbl, v) for lbl, v in items[:3]]
    if len(items) > 3:
        f["bottom"] = item(*items[-1])
    if shares and len(items) > 3:
        f["top3_share_display"] = f"{sum(v for _, v in items[:3]) / total * 100:.1f}%"
    return f


# --------------------------------------------------------------------------- the number check
_NUM_RE = re.compile(r"(?<![\w.])[-+]?₹?\d[\d,]*(?:\.\d+)?")


def _values(x) -> list[str]:
    out: list[str] = []
    if isinstance(x, dict):
        for v in x.values():
            out += _values(v)
    elif isinstance(x, list):
        for v in x:
            out += _values(v)
    elif isinstance(x, (int, float)) and not isinstance(x, bool):
        out.append(str(x))
    elif isinstance(x, str):
        out += _NUM_RE.findall(x)
    return out


def _norm(s: str) -> str:
    s = s.replace("₹", "").replace(",", "").lstrip("+")
    try:
        v = float(s)
    except ValueError:
        return s
    return f"{v:.2f}".rstrip("0").rstrip(".")


def allowed_numbers(*fact_sets) -> set[str]:
    nums = {_norm(v) for f in fact_sets for v in _values(f)}
    nums |= {str(i) for i in range(0, 13)}  # "top 3", "two of the …"
    return nums


def unsupported_numbers(text: str, allowed: set[str]) -> list[str]:
    """Numbers in `text` that are not one of the facts (years in labels are facts too)."""
    bad = []
    for raw in _NUM_RE.findall(text or ""):
        n = _norm(raw)
        if n not in allowed:
            bad.append(raw)
    return bad

"""Custom metrics: built through the chat pipeline, saved, reused on reports.

Saving takes the SQL of the user's OWN successful chat answer from the query
log (never SQL from the browser), checks it again (validator, role), runs it
once to learn its shape and decides whether its period can follow a report's
period:

  * re-datable: the query's only date logic is its own period's date literals
    (the same strict rule as the chat's headline-tile comparison), so moving
    the literals to another period is like-for-like;
  * otherwise it stays fixed to the period (and place) it was built for, and the
    report says so; it is never re-dated by guesswork.

Because the SQL was not vetted like a catalogue metric, the report is careful
with what it derives from the result:

  * shape: a figure only for one row with one number; a trend or ranking only
    for exactly one label and one number; anything else is shown as a table;
  * totals and shares only when the value is a plain SUM or COUNT (not an
    average, rate, ratio or distinct count, which do not add up);
  * a query with LIMIT is a "top N" (no total or shares of a cut list);
  * partial periods of a trend are found from its own buckets and the data's
    coverage, so peaks and changes never compare a part-period.

Its query is re-checked (validator and role) on every run.
"""
from __future__ import annotations

import dataclasses
import decimal
import json
import re
import sqlite3
from datetime import date, datetime, timedelta

import sqlglot
from sqlglot import exp

from app.reports.catalogue import Metric

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")
_YM = re.compile(r"^\d{4}-\d{2}$")
_DATE_LOGIC = re.compile(r"\b(extract|date_trunc|timestamp_trunc|datetime_trunc|format_date|format_timestamp|"
                         r"current_date|current_timestamp|current_datetime|date_sub|date_add|date_diff|"
                         r"timestamp_sub|timestamp_add|interval|last_day|generate_date_array|parse_date)\b", re.I)
_YEAR_NUM = re.compile(r"(?<![\d'-])(19|20)\d{2}(?![\d'-])")
_DATEISH_COL = re.compile(r"(date|month|week|day|year|period|quarter)", re.I)
_RUPEES = re.compile(r"(amount|payment|rupee|inr|value_rs)", re.I)
_PERCENT = re.compile(r"(pct|percent|share|rate|ratio)", re.I)
_NON_ADDITIVE_NAME = re.compile(r"(avg|average|mean|median|pct|percent|share|rate|ratio|per_|_per\b|growth|change)", re.I)
_NON_ADDITIVE_FN = {"avg", "div", "safedivide", "window", "percentilecont", "percentiledisc", "approxquantile",
                    "median", "stddev", "variance"}


class CustomError(Exception):
    pass


def _d(s) -> date:
    return datetime.fromisoformat(str(s)[:10]).date()


# --------------------------------------------------------------------------- period
def move_period(sql: str, frm: tuple[date, date], to: tuple[date, date]) -> str | None:
    """The same query for another period (literal rewrite), or None when that
    would not be certainly like-for-like."""
    if _DATE_LOGIC.search(sql):
        return None
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return None
    (a, z), (a2, z2) = frm, to
    moves = {a.isoformat(): a2.isoformat(), z.isoformat(): z2.isoformat(),
             (z - timedelta(days=1)).isoformat(): (z2 - timedelta(days=1)).isoformat()}
    found: set[str] = set()
    for lit in list(tree.find_all(exp.Literal)):
        if lit.is_string and _ISO.match(lit.this):
            day = lit.this[:10]
            if day not in moves:
                return None
            found.add(day)
            lit.set("this", moves[day] + lit.this[10:])
        elif not lit.is_string and _YEAR_NUM.fullmatch(lit.this or ""):
            return None
    if a.isoformat() not in found or not ({z.isoformat(), (z - timedelta(days=1)).isoformat()} & found):
        return None
    return tree.sql(dialect="bigquery")


def _data_bounds(sql: str) -> tuple[date, date] | None:
    """(first, last) day that every dated table in the query has data for."""
    from app.config import get_settings
    from app.semantic.profile import get_profile

    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return None
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    names = {(t.name or "").lower() for t in tree.find_all(exp.Table)} - ctes
    by_name = {v.lower(): k for k, v in get_settings().table_map.items()}
    prof = get_profile().get("tables") or {}
    lo = hi = None
    for n in names:
        for first, last in ((prof.get(by_name.get(n, ""), {}) or {}).get("dates") or {}).values():
            f, l = _d(first), _d(last)
            lo, hi = (f if lo is None else max(lo, f)), (l if hi is None else min(hi, l))
    return (lo, hi) if lo and hi else None


# --------------------------------------------------------------------------- place and dates in the SQL
_GEO_COL = re.compile(r"(state|district)", re.I)


def _geo_names() -> tuple[dict[int, str], dict[int, str]]:
    try:
        from app.semantic.geography import get_geography

        g = get_geography()
        g.load()
        districts = {d["district_code"]: f"{d['district_name']}, {d['state_name']}"
                     for ds in g._district_by_name.values() for d in ds if d.get("district_code") is not None}
        return dict(g._state_name_by_code), districts
    except Exception:  # noqa: BLE001
        return {}, {}


def place_in_sql(sql: str) -> str | None:
    """Where the query is filtered to, read from the SQL itself (a follow-up
    question can carry a place from the conversation that the log does not
    show): names when they can be read, a plain caution when they cannot,
    None when the query has no place filter."""
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return "Place as filtered in the saved query"
    found: list[str] = []
    unclear = False
    states = districts = None
    for node in tree.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.In):
            col, lits = node.this, list(node.expressions)
        else:
            sides = [node.left, node.right]
            cols = [x for x in sides if x.find(exp.Column) is not None and not isinstance(x, exp.Literal)]
            lits = [x for x in sides if isinstance(x, exp.Literal)]
            col = cols[0] if len(cols) == 1 else None
        c = col.find(exp.Column) if col is not None else None
        if c is None or not lits or not _GEO_COL.search(c.name or ""):
            continue
        if not all(isinstance(x, exp.Literal) for x in lits):
            unclear = True
            continue
        name = (c.name or "").lower()
        for lit in lits:
            if lit.is_string:
                found.append(str(lit.this).title())
                continue
            try:
                code = int(lit.this)
            except ValueError:
                unclear = True
                continue
            if states is None:
                states, districts = _geo_names()
            hit = (districts or {}).get(code) if "district" in name else (states or {}).get(code)
            if hit:
                found.append(hit)
            else:
                unclear = True
    if found:
        return ", ".join(dict.fromkeys(found))
    return "Place as filtered in the saved query" if unclear else None


def dates_in_sql(sql: str) -> str | None:
    """A label for date filters the log did not resolve to a period, or None."""
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return "Dates as set in the saved query"
    if any(lit.is_string and _ISO.match(lit.this) for lit in tree.find_all(exp.Literal)):
        return "Dates as set in the saved query"
    if re.search(r"\b(current_date|current_timestamp|current_datetime)\b", sql, re.I):
        return "Dates relative to today, as set in the saved query"
    return None


# --------------------------------------------------------------------------- shape
def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, decimal.Decimal)):
        return float(v)
    return None


def detect(columns: list[str], rows: list[dict]) -> dict:
    """value: one row, one number. trend / ranking: exactly one label and one
    number. Anything else is a list (shown as a table, nothing derived)."""
    if not rows or not columns:
        return {"shape": "list", "label_col": None, "value_col": None}
    numeric = [c for c in columns if any(r.get(c) is not None for r in rows)
               and all(_num(r.get(c)) is not None for r in rows if r.get(c) is not None)]
    labels = [c for c in columns if c not in numeric]
    if len(rows) == 1 and len(numeric) == 1:  # e.g. "which state created the most": keep the name
        return {"shape": "value", "label_col": labels[0] if len(labels) == 1 else None, "value_col": numeric[0]}
    if len(numeric) == 1 and len(labels) == 1:
        lab = labels[0]
        vals = [str(r.get(lab) or "") for r in rows[:12]]
        dateish = bool(_DATEISH_COL.search(lab)) or all(_ISO.match(v) or _YM.match(v) for v in vals)
        return {"shape": "trend" if dateish else "ranking", "label_col": lab, "value_col": numeric[0]}
    return {"shape": "list", "label_col": None, "value_col": None}


_AUTO_COL = re.compile(r"^f\d+_$")  # BigQuery's name for an unnamed column (SELECT SUM(x))


def _projection(select: exp.Expression, name: str, columns: list[str] | None = None) -> exp.Expression | None:
    """The SELECT item that produces column `name` (by alias, else by position)."""
    if not isinstance(select, exp.Select):
        return None
    hit = next((e for e in select.expressions if e.alias_or_name.lower() == name.lower()), None)
    if hit is None and columns and name in columns and len(select.expressions) == len(columns) \
            and not any(isinstance(e, exp.Star) for e in select.expressions):
        hit = select.expressions[columns.index(name)]
    return hit


def _value_text(sql: str, value_col: str | None, columns: list[str] | None = None) -> str:
    """The value column's name plus the expression that computes it (for its unit)."""
    if not value_col:
        return ""
    try:
        e = _projection(sqlglot.parse_one(sql, read="bigquery"), value_col, columns)
    except Exception:  # noqa: BLE001
        e = None
    return f"{value_col} {e.sql(dialect='bigquery') if e is not None else ''}"


def unit_for(col: str | None, text: str = "") -> str:
    t = f"{col or ''} {text}"
    if _PERCENT.search(t) or (re.search(r"/|safe_divide", t, re.I) and re.search(r"\*\s*100\b|\b100\s*\*", t)):
        return "percent"
    if _RUPEES.search(t):
        return "rupees"
    return "count"


def is_additive(sql: str, value_col: str | None, columns: list[str] | None = None) -> bool:
    """True only when the value is certainly a plain SUM or COUNT, so values of
    different rows can be added up (a total, shares)."""
    if not value_col or (_NON_ADDITIVE_NAME.search(value_col) and not _AUTO_COL.match(value_col)):
        return False
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return False
    e = _projection(tree, value_col, columns)
    for _ in range(4):  # follow a pass-through column into the CTE that computes it
        if e is None:
            return False
        inner = e.this if isinstance(e, exp.Alias) else e
        if isinstance(inner, exp.Column):
            name, nxt = inner.name, None
            for cte in tree.find_all(exp.CTE):
                p = _projection(cte.this, name)
                if p is not None and p is not e:
                    nxt = p
                    break
            e = nxt
            continue
        keys = {n.key for n in inner.find_all(exp.Expression)}
        if keys & _NON_ADDITIVE_FN or any(c.args.get("distinct") or isinstance(c.this, exp.Distinct)
                                          for c in inner.find_all(exp.Count)):
            return False
        return bool(inner.find(exp.Sum, exp.Count))
    return False


def _limit(sql: str) -> int | None:
    try:
        lim = sqlglot.parse_one(sql, read="bigquery").args.get("limit")
        return int(lim.expression.name) if lim is not None and lim.expression is not None else None
    except Exception:  # noqa: BLE001
        return None


def _label_date(s: str) -> date | None:
    s = str(s or "")
    if _YM.match(s):
        return date(int(s[:4]), int(s[5:7]), 1)
    if _ISO.match(s):
        try:
            return _d(s)
        except ValueError:
            return None
    for fmt in ("%b %Y", "%B %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def guess_grain(labels: list[str]) -> str | None:
    ds = [_label_date(x) for x in labels]
    if len(ds) < 2 or any(d is None for d in ds):
        return None
    ds = sorted(ds)  # type: ignore[arg-type]
    gaps = {(b - a).days for a, b in zip(ds, ds[1:])}
    if gaps == {1}:
        return "day"
    if gaps == {7}:
        return "week"
    if all(d.day == 1 for d in ds) and gaps <= set(range(28, 32)):
        return "month"
    return None


def _bucket_end(d: date, grain: str) -> date:
    if grain == "day":
        return d + timedelta(days=1)
    if grain == "week":
        return d + timedelta(days=7)
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def partial_buckets(labels: list[str], grain: str, start: date | None, end: date | None,
                    bounds: tuple[date, date] | None) -> list[str]:
    """Buckets only partly inside the period or the data."""
    out = []
    for lab in labels:
        d = _label_date(lab)
        if d is None:
            continue
        z = _bucket_end(d, grain)
        if (start and d < start) or (end and z > end) or (bounds and (d < bounds[0] or z - timedelta(days=1) > bounds[1])):
            out.append(lab)
    return out


def _pretty_label(lab: str, grain: str) -> str:
    d = _label_date(lab)
    if d is None:
        return lab
    return {"month": f"{d:%b %Y}", "week": f"Week of {d:%d %b %Y}"}.get(grain, f"{d:%d %b %Y}")


def charts_for(shape: str) -> tuple[str, ...]:
    return {"value": ("tile",), "trend": ("line", "bar", "area", "table"), "ranking": ("bar", "pie", "table"),
            "list": ("table",)}[shape]


def as_metric(rec: dict, top_n: int | None = None) -> Metric:
    """A catalogue-like Metric for a saved custom metric (facts and charts reuse it)."""
    q = (rec.get("question") or "").strip().strip("\"'“”").strip()
    explain = (rec.get("description") or "").strip()
    if q:
        explain = (explain + " " if explain else "") + f"Saved from Chat: “{q}”."
    explain = explain or "Saved from a chat answer."
    charts = charts_for(rec["shape"])
    if rec["shape"] == "ranking" and not rec.get("additive"):
        charts = ("bar", "table")  # a pie is parts of a whole: only for values that add up
    return Metric(id=f"custom:{rec['id']}", category="My metrics", title=rec["name"], explainer=explain,
                  shape=rec["shape"], unit=rec["unit"], charts=charts, table="", date_col=None, state_col=None,
                  measure=rec.get("measure") or "Value", top_n=top_n, additive=bool(rec.get("additive")))


# --------------------------------------------------------------------------- run
def _clean(rows: list[dict]) -> list[dict]:
    return [{k: (float(v) if isinstance(v, decimal.Decimal) else v.isoformat() if isinstance(v, (date, datetime))
                 else v) for k, v in r.items()} for r in rows]


def run_checked(sql: str, role: str) -> tuple[list[str], list[dict]]:
    from app.config import get_settings
    from app.db.bigquery_client import get_bigquery_client
    from app.sql_safety.rbac_filter import check_rbac
    from app.sql_safety.validator import validate_sql

    v = validate_sql(sql)
    if not v.ok:
        raise CustomError(f"Query refused: {v.reason}")
    rb = check_rbac(sql, role)
    if not rb.allowed:
        raise CustomError(rb.reason or "Outside your access level.")
    res = get_bigquery_client().run_select(sql, max_rows=get_settings().bq_max_result_rows)
    if not res.ok:
        raise CustomError("Could not run this metric on the data. Please try again.")
    return list(res.columns), _clean(res.rows)


def build(user: str, role: str, query_id: str, name: str, description: str | None,
          meaning: str | None = None) -> dict:
    """A custom-metric record from the user's own successful chat answer."""
    from app.query_log.logger import DB_PATH

    with sqlite3.connect(DB_PATH) as c:
        row = c.execute("SELECT user_id, generated_sql, execution_status, original_question, resolved_period, "
                        "resolved_geography FROM query_log WHERE query_id = ?", (query_id,)).fetchone()
    if not row or row[0] != user:
        raise CustomError("Answer not found.")
    if row[2] != "success" or not row[1]:
        raise CustomError("Only a successful answer can be saved as a metric.")
    sql = row[1]
    try:
        period = json.loads(row[4]) if row[4] else None
        geo = json.loads(row[5]) if row[5] else None
    except ValueError:
        period, geo = None, None
    if not (isinstance(period, dict) and period.get("start") and period.get("end")):
        label = dates_in_sql(sql)  # dates carried from the conversation: shown, never moved
        period = {"label": label} if label else None
    cols, rows = run_checked(sql, role)
    shape = detect(cols, rows)
    redatable = bool(period and period.get("start")) and move_period(
        sql, (_d(period["start"]), _d(period["end"])), (_d(period["start"]), _d(period["end"]))) is not None
    place = ", ".join(g["name"] for g in geo if isinstance(g, dict) and g.get("name")) if isinstance(geo, list) else ""
    place = place or place_in_sql(sql) or ""  # the SQL is the truth when the log has no place
    value_col = shape["value_col"]
    question = (meaning or "").strip()[:300] or (row[3] or "").strip()[:300]
    measure = "Value" if not value_col or _AUTO_COL.match(value_col) else value_col.replace("_", " ").capitalize()
    return {"name": (name or "").strip()[:80] or question[:80] or "Custom metric",
            "description": (description or "").strip()[:400], "question": question, "sql": sql,
            "period": period, "place": place or "All India", "shape": shape["shape"],
            "unit": unit_for(value_col, _value_text(sql, value_col, cols)), "measure": measure,
            "label_col": shape["label_col"], "value_col": value_col, "redatable": redatable,
            "additive": shape["shape"] in ("trend", "ranking") and is_additive(sql, value_col, cols)}


def compute(rec: dict, start: date, end: date, state_code: int | None, role: str) -> dict:
    """A report block for a saved custom metric (the same block shape as compute_block)."""
    from app.reports import facts as F
    from app.reports.compute import metric_meta

    notes: list[str] = []
    sql = rec["sql"]
    per = rec.get("period") or {}
    own = (_d(per["start"]), _d(per["end"])) if per.get("start") and per.get("end") else None
    if rec["redatable"] and own:
        moved = move_period(sql, own, (start, end))
        if moved is None:
            raise CustomError("This metric's period could not be moved to the report period.")
        sql, (ps, pe), label = moved, (start, end), F.period_label(start, end)
        b = _data_bounds(sql)
        if b and (b[0] > start or b[1] < end - timedelta(days=1)):
            notes.append("The data does not fully cover this period for this metric.")
    else:
        ps, pe = own if own else (None, None)
        label = per.get("label") or (F.period_label(*own) if own else "All available data")
        notes.append(f"Fixed to the period it was built for ({label}); it does not follow the report period."
                     if own else "Fixed to the dates set in its query; it does not follow the report period."
                     if per.get("label") else "Uses all available data; it does not follow the report period.")
    if state_code is not None:
        notes.append(f"Built for {rec.get('place') or 'All India'}; the report's state filter does not apply.")

    cols, rows = run_checked(sql, role)
    shape, lab, val = rec["shape"], rec.get("label_col"), rec.get("value_col")
    lim = _limit(sql)
    if lim and len(rows) >= lim and shape not in ("ranking", "value"):
        notes.append(f"Shows the first {lim} rows only.")
    m = as_metric(rec, top_n=lim if lim and shape == "ranking" and len(rows) >= lim else None)
    meta = metric_meta(m) | {"custom": True, "redatable": bool(rec["redatable"]), "period_bound": bool(rec["redatable"]),
                             "built_for": {"period": (rec.get("period") or {}).get("label"), "place": rec.get("place")}}
    block: dict = {"metric": meta, "start": start.isoformat(), "end": end.isoformat(), "state_code": None,
                   "place": rec.get("place") or "All India", "period_label": label,
                   "coverage": {"status": "custom", "note": " ".join(notes)}, "grain": None}
    if shape == "value" and val:
        v = _num(rows[0].get(val)) if rows else None
        facts = F.value_facts(m, v or 0.0, None, label, None)
        if lab and rows and rows[0].get(lab) is not None:
            facts["label"] = str(rows[0][lab])  # whose figure it is ("which state …")
        block.update(columns=["value"], rows=[{"value": v or 0.0}], facts=facts)
    elif shape == "trend" and lab and val and all(lab in r for r in rows):
        norm = [{"period": str(r.get(lab)), "value": _num(r.get(val)) or 0.0} for r in rows]
        if all(_label_date(r["period"]) for r in norm):
            norm.sort(key=lambda r: _label_date(r["period"]))  # type: ignore[arg-type, return-value]
        grain = guess_grain([r["period"] for r in norm])
        partial = partial_buckets([r["period"] for r in norm], grain, ps, pe, _data_bounds(sql)) if grain else []
        if grain:  # readable labels, as in catalogue trends ("Jan 2026")
            pretty = {r["period"]: _pretty_label(r["period"], grain) for r in norm}
            norm = [r | {"period": pretty[r["period"]]} for r in norm]
            partial = [pretty.get(x, x) for x in partial]
        block.update(columns=["period", "value"], rows=norm, grain=grain,
                     facts=F.trend_facts(m, norm, start, end, grain or "period", {}, partial=partial))
    elif shape == "ranking" and lab and val:
        norm = sorted(({"label": str(r.get(lab)), "value": _num(r.get(val)) or 0.0} for r in rows),
                      key=lambda r: -r["value"])  # "leads" and "top" in the facts must be true
        block.update(columns=["label", "value"], rows=norm, facts=F.breakdown_facts(m, norm, "label"))
        block["metric"]["label_name"] = lab.replace("_", " ").capitalize()
    else:
        block["metric"] = meta | {"shape": "list", "charts": ["table"]}
        block.update(columns=cols, rows=rows, facts={"number_of_rows": len(rows)})
    return block

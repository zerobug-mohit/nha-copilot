"""Data-aware verification of generated SQL (generic — no per-question rules).

The safety validator answers "is this query allowed?". These checks answer
"can this query be RIGHT, given what is actually in the data?":

  literal_check   every string literal compared with a categorical column must
                  be a value that column really stores (case-aware: UPPER(col)
                  is compared with upper-cased values). Catches
                  `state_name = 'North East'`, `facility_type_name = 'AIIMS'`,
                  `payment_status = 'PENDING '`.
  period_check    a date filter on a question that names no time at all is an
                  invented period (e.g. "= CURRENT_DATE()").
  fanout_check    in an aggregate query, every joined table that is not the
                  measure source must be unique on its join keys — verified
                  once per (table, keys) against BigQuery and cached. Catches
                  double counting through any join, not just the master table.
  diagnose_empty  after 0 rows, test each WHERE condition on its own and report
                  the one(s) that match nothing — fed to the repair step and,
                  if the empty answer stands, shown to the user.

Each check returns a repair instruction (str) or None.
"""
from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp

from app.config import get_settings
from app.semantic import probe_cache
from app.semantic import profile as P

logger = logging.getLogger(__name__)

_unique_cache: dict[tuple[str, tuple[str, ...]], tuple[int, int]] = {}
_TIME_WORD_RE = re.compile(
    r"\d|today|yesterday|tomorrow|week|month|year|quarter|\bfy\b|daily|monthly|weekly|annual|date|day|"
    r"recent|latest|last|past|since|till|until|before|after|current|now|trend|over time|growth|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|"
    r"aaj|kal|mahine|saal|हाल|अभी|आज|कल|महीन|साल|वर्ष|सप्ताह|तिमाही",
    re.IGNORECASE)


def _parse(sql: str):
    try:
        return sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001 - parse errors are the validator's/dry run's job
        return None


def _key_by_table() -> dict[str, str]:
    return {v.lower(): k for k, v in get_settings().table_map.items()}


def _aliases(stmt) -> dict[str, str]:
    """alias/name (lower) → profile table key, for base tables in the query."""
    keys = _key_by_table()
    out: dict[str, str] = {}
    for t in stmt.find_all(exp.Table):
        key = keys.get(t.name.lower())
        if key:
            out[t.name.lower()] = key
            if t.alias:
                out[t.alias.lower()] = key
    return out


def _column_table(col: exp.Column, aliases: dict[str, str], tables: dict) -> str | None:
    if col.table:
        return aliases.get(col.table.lower())
    owners = [k for k in dict.fromkeys(aliases.values())
              if col.name in ((tables.get(k) or {}).get("text") or {})
              or col.name in ((tables.get(k) or {}).get("dates") or {})]
    return owners[0] if len(owners) == 1 else None


def _unwrap(e) -> tuple[exp.Column | None, str]:
    """Column inside UPPER/LOWER/TRIM wrappers → (column, case mode)."""
    mode = "exact"
    while isinstance(e, (exp.Upper, exp.Lower, exp.Trim, exp.Paren, exp.Cast)):
        if isinstance(e, exp.Upper):
            mode = "upper"
        elif isinstance(e, exp.Lower):
            mode = "lower"
        e = e.this
    return (e, mode) if isinstance(e, exp.Column) else (None, mode)


def _string_lits(node) -> list[str]:
    if isinstance(node, exp.Literal) and node.is_string:
        return [node.this]
    return []


# --------------------------------------------------------------------------- #
_exists_cache: dict[tuple[str, str, str, str], bool] = {}


def _exists_live(bq, key: str, col: str, mode: str, value: str) -> bool:
    """Is `value` stored in a high-cardinality column? (cached live lookup)"""
    ck = (key, col, mode, value)
    if ck not in _exists_cache:
        lhs = {"upper": f"UPPER(`{col}`)", "lower": f"LOWER(`{col}`)"}.get(mode, f"`{col}`")
        lit = value.replace("\\", "\\\\").replace("'", "\\'")
        res = bq.run_select(f"SELECT COUNT(*) AS n FROM {get_settings().table_ref(key)} WHERE {lhs} = '{lit}'")
        if not res.ok or not res.rows:
            return True  # can't tell: don't block
        _exists_cache[ck] = int(list(res.rows[0].values())[0] or 0) > 0
    return _exists_cache[ck]


def literal_check(sql: str, bq=None) -> str | None:
    stmt = _parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables:
        return None
    aliases = _aliases(stmt)
    problems: list[str] = []
    lookups = 0
    for cond in list(stmt.find_all(exp.EQ, exp.NEQ)) + list(stmt.find_all(exp.In)):
        if isinstance(cond, exp.In):
            col, mode = _unwrap(cond.this)
            lits = [v for e in cond.expressions for v in _string_lits(e)]
        else:
            col, mode = _unwrap(cond.left)
            lits = _string_lits(cond.right)
            if col is None:
                col, mode = _unwrap(cond.right)
                lits = _string_lits(cond.left)
        if col is None or not lits:
            continue
        key = _column_table(col, aliases, tables)
        meta = ((tables.get(key) or {}).get("text", {}).get(col.name)) if key else None
        if meta is None:
            continue
        stored = meta.get("values")
        if not stored:
            if bq is not None and lookups < 4:
                lookups += 1
                bad = [v for v in lits[:3] if not _exists_live(bq, key, col.name, mode, v)]
                if bad:
                    problems.append(f"{', '.join(repr(b) for b in bad)} does not occur in {key}.{col.name} "
                                    f"(checked against the data).")
            continue
        norm = {"upper": str.upper, "lower": str.lower}.get(mode, lambda x: x)
        have = {norm(v) for v in stored}
        bad = [v for v in lits if v not in have]
        if bad:
            sample = ", ".join(f"'{v}'" for v in list(stored)[:15])
            more = f" … (+{len(stored) - 15} more)" if len(stored) > 15 else ""
            problems.append(f"{', '.join(repr(b) for b in bad)} is not a value stored in {key}.{col.name}. "
                            f"Stored values: {sample}{more}.")
    if not problems:
        return None
    return ("FILTER VALUES THAT DO NOT EXIST IN THE DATA (the query would silently match nothing or "
            "miss rows):\n- " + "\n- ".join(problems[:4]) +
            "\nUse only stored values (all spellings of the same meaning, or UPPER(col) with upper-cased "
            "values). For places or regions use the LGD code filters from GROUNDED FILTERS / RESOLVED "
            "ENTITIES, never a name the data does not contain.")


def period_check(sql: str, question: str, resolved: dict | None, clar_text: str = "") -> str | None:
    if (resolved or {}).get("period") or _TIME_WORD_RE.search(question + " " + clar_text):
        return None
    stmt = _parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables:
        return None
    aliases = _aliases(stmt)
    where = stmt.args.get("where")
    if where is None:
        return None
    for col in where.find_all(exp.Column):
        key = _column_table(col, aliases, tables)
        if key and col.name in ((tables.get(key) or {}).get("dates") or {}):
            lo, hi = tables[key]["dates"][col.name]
            return (f"INVENTED PERIOD: the user named no time period, but the query filters on {col.name}. "
                    f"Remove every date condition — the answer must cover all the data "
                    f"({key}.{col.name} runs from {lo} to {hi}).")
    return None


_COMPARE_RE = re.compile(r"\b(vs\.?|versus|compare[ds]?|comparison|than|growth|change|before|after|"
                         r"month[- ]on[- ]month|year[- ]on[- ]year|mom|yoy|tulna)\b|तुलना", re.IGNORECASE)
_NOW_RE = re.compile(r"\bCURRENT_(DATE|DATETIME|TIMESTAMP)\b|\bNOW\s*\(", re.IGNORECASE)


def period_match_check(sql: str, text: str, resolved: dict | None) -> str | None:
    """The period was decided in code (time_resolver); the query must use exactly it.

    Requires the start date and the end date (exclusive, or the inclusive day
    before it) as literals, and no CURRENT_DATE()-style "now", which would
    re-anchor the period to today. Questions comparing periods are left to the
    model (they legitimately hold several ranges)."""
    period = (resolved or {}).get("period") or {}
    start, end = period.get("start"), period.get("end")
    if not start or not end or period.get("outside_data_window") or _COMPARE_RE.search(text or ""):
        return None
    import datetime as _d

    last = (_d.date.fromisoformat(end) - _d.timedelta(days=1)).isoformat()
    has_now = bool(_NOW_RE.search(sql))
    if not has_now and start in sql and (end in sql or last in sql):
        return None
    return (f"PERIOD MISMATCH: the period is already decided — {period.get('label')}: from {start} "
            f"(inclusive) to {end} (exclusive). Filter the date column with exactly "
            f"DATE(<date column>) >= '{start}' AND DATE(<date column>) < '{end}'"
            + (" and remove CURRENT_DATE()/CURRENT_TIMESTAMP() — the period must not depend on today"
               if has_now else "") + ". Do not compute the dates yourself.")


_SHARE_Q_RE = re.compile(r"\b(percent|percentage|share|proportion|fraction|contribut\w*|hissa|pratishat)\b|%|"
                         r"प्रतिशत|हिस्सा", re.IGNORECASE)
# Only columns NAMED like a percentage: "share" alone also names the Scan & Share
# product (total_shares = transactions), so it never marks a percentage column.
_SHARE_COL_RE = re.compile(r"pct|percent|proportion|ratio|fraction|share_of|of_total", re.IGNORECASE)
_PRODUCT_RE = re.compile(r"scan\s*(?:&|and|n)?\s*share", re.IGNORECASE)
_CHANGE_COL_RE = re.compile(r"growth|change|increase|decrease|diff|delta", re.IGNORECASE)


def result_check(question: str, columns: list[str], rows: list[dict], resolved: dict | None,
                 grounding: dict | None, failures: list[dict] | None = None) -> str | None:
    """Sanity of the RESULT for share questions (the SQL ran; is the number possible?).

    * a share below 0% or above 100% is impossible (growth / change columns excepted);
    * a share of exactly 100% for one place or filtered group usually means the
      total was filtered too (Bihar / Bihar). Asked once per question: a second
      100% is accepted, since some rates really are 100%."""
    q = _PRODUCT_RE.sub(" ", question or "")
    if not rows or not _SHARE_Q_RE.search(q) or _COMPARE_RE.search(q):
        return None
    cols = [c for c in columns if _SHARE_COL_RE.search(c) and not _CHANGE_COL_RE.search(c)]
    vals = [(c, float(r[c])) for r in rows for c in cols
            if isinstance(r.get(c), (int, float)) and not isinstance(r.get(c), bool)]
    bad = [(c, v) for c, v in vals if v < -1e-9 or v > 100.0001]
    if bad:
        c, v = bad[0]
        return (f"IMPLAUSIBLE RESULT: {c} = {v:g}, but a share must lie between 0 and 100. Check the numerator "
                "(the part) and the denominator (the whole), and multiply by 100.0 exactly once.")
    part = bool((resolved or {}).get("geography") or (grounding or {}).get("filters"))
    asked_before = any(str(f.get("error", "")).startswith("IMPLAUSIBLE RESULT: a share of exactly 100%")
                       for f in failures or [])
    if part and not asked_before and len(rows) == 1 and vals and all(abs(v - 100) < 1e-6 for _, v in vals):
        return ("IMPLAUSIBLE RESULT: a share of exactly 100% — the numerator and the denominator count the same "
                "rows. For the share of a place or group in a total, filter ONLY the numerator: the denominator "
                "is the WHOLE (all states / all rows in the period). Use pattern C: "
                "100.0 * SUM(IF(<condition>, <measure>, 0)) / NULLIF(SUM(<measure>), 0) with no place filter in "
                "WHERE.")
    return None


def _inflatable_aggs(stmt) -> list:
    """Aggregates that duplicated rows would change (COUNT(DISTINCT …), MIN, MAX are immune)."""
    out = []
    for agg in stmt.find_all(exp.AggFunc):
        if isinstance(agg, (exp.Min, exp.Max)):
            continue
        if isinstance(agg, exp.Count) and isinstance(agg.this, exp.Distinct):
            continue
        out.append(agg)
    return out


def _is_unique(bq, key: str, cols: tuple[str, ...]) -> tuple[int, int] | None:
    ck = (key, cols)
    if ck not in _unique_cache and (hit := probe_cache.get("unique", ck)):
        _unique_cache[ck] = tuple(hit)
    if ck not in _unique_cache:
        ref = get_settings().table_ref(key)
        cols_sql = ', "|", '.join(f"IFNULL(CAST(`{c}` AS STRING), '~')" for c in cols)
        res = bq.run_select(f"SELECT COUNT(*) AS n, COUNT(DISTINCT CONCAT({cols_sql})) AS d FROM {ref}")
        if not res.ok or not res.rows:
            return None
        _unique_cache[ck] = (int(res.rows[0].get("n") or 0), int(res.rows[0].get("d") or 0))
        probe_cache.put("unique", ck, list(_unique_cache[ck]))
    return _unique_cache[ck]


def fanout_check(sql: str, bq) -> str | None:
    stmt = _parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables or not list(stmt.find_all(exp.Join)):
        return None
    aggs = _inflatable_aggs(stmt)
    if not aggs:
        return None
    aliases = _aliases(stmt)
    measures = {k for agg in aggs for c in agg.find_all(exp.Column)
                if (k := _column_table(c, aliases, tables))}
    keys = _key_by_table()
    # Every base table in the query (FROM and JOINs) that is not a measure source
    # must be unique on the columns it is joined by.
    for t in stmt.find_all(exp.Table):
        key = keys.get(t.name.lower())
        if not key or key in measures or not isinstance(t.parent, (exp.From, exp.Join)):
            continue
        alias = (t.alias or t.name).lower()
        cols = tuple(sorted({c.name for j in stmt.find_all(exp.Join) if j.args.get("on") is not None
                             for c in j.args["on"].find_all(exp.Column) if (c.table or "").lower() == alias}))
        if not cols:
            continue
        nd = _is_unique(bq, key, cols)
        if nd and nd[1] < nd[0]:
            n, d = nd
            return (f"DOUBLE COUNTING: {key} has {n:,} rows but only {d:,} distinct ({', '.join(cols)}), so "
                    f"joining it on {', '.join(cols)} repeats rows and inflates every SUM/COUNT. Join a "
                    f"de-duplicated subquery instead — JOIN (SELECT DISTINCT {', '.join(cols)}, <columns you "
                    f"need> FROM <{key} table>) — or filter on the code column directly without the join.")
    return None


# --------------------------------------------------------------------------- #
def diagnose_empty(sql: str, bq, max_checks: int = 6) -> list[str]:
    """Which WHERE conditions match nothing on their own? → human-readable lines."""
    stmt = _parse(sql)
    if stmt is None or not isinstance(stmt, exp.Select) or stmt.args.get("where") is None:
        return []
    conds = list(stmt.args["where"].this.flatten()) if isinstance(stmt.args["where"].this, exp.And) \
        else [stmt.args["where"].this]
    tables = P.get_profile().get("tables", {})
    aliases = _aliases(stmt)
    out: list[str] = []
    for cond in conds[:max_checks]:
        probe = stmt.copy()
        for arg in ("group", "order", "limit", "having", "qualify"):
            probe.set(arg, None)
        probe = probe.select(exp.Count(this=exp.Star()).as_("n"), append=False).where(cond.copy(), append=False)
        res = bq.run_select(probe.sql(dialect="bigquery"))
        if not res.ok or not res.rows or int(list(res.rows[0].values())[0] or 0) > 0:
            continue
        rng = _threshold_range(stmt, cond, conds, bq)
        if rng:
            out.append(rng)
            continue
        line = f"No rows match {cond.sql(dialect='bigquery')}"
        for col in cond.find_all(exp.Column):
            key = _column_table(col, aliases, tables)
            if key and col.name in ((tables.get(key) or {}).get("dates") or {}):
                lo, hi = tables[key]["dates"][col.name]
                line += f" — {key} data runs from {lo} to {hi}"
                break
        out.append(line)
    return out


THRESHOLD_EMPTY = "Nothing passes the threshold"


def _threshold_range(stmt, cond, conds, bq) -> str | None:
    """`<computed value> < 20` matched nothing: report the range the value actually
    takes (on rows passing the other conditions). A threshold nothing passes usually
    means the value is computed on the wrong base, not that the answer is 'none'."""
    if not isinstance(cond, (exp.LT, exp.LTE, exp.GT, exp.GTE)):
        return None
    left, right = cond.left, cond.right
    if isinstance(left, exp.Literal) and not isinstance(right, exp.Literal):
        left, right = right, left
    if isinstance(left, exp.Literal) or not isinstance(right, exp.Literal) or right.is_string:
        return None
    probe = stmt.copy()
    for arg in ("group", "order", "limit", "having", "qualify"):
        probe.set(arg, None)
    others = [c.copy() for c in conds if c is not cond]
    probe = probe.select(exp.Min(this=left.copy()).as_("lo"), exp.Max(this=left.copy()).as_("hi"),
                         append=False)
    probe.set("where", exp.Where(this=exp.and_(*others)) if others else None)
    res = bq.run_select(probe.sql(dialect="bigquery"))
    if not res.ok or not res.rows:
        return None
    lo, hi = res.rows[0].get("lo"), res.rows[0].get("hi")
    if lo is None or hi is None:
        return None
    fmt = lambda v: f"{v:,.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else f"{v:,}"  # noqa: E731
    op = {exp.LT: "below", exp.LTE: "at or below", exp.GT: "above", exp.GTE: "at or above"}[type(cond)]
    if left is not cond.left:  # literal was on the left: flip the direction
        op = {"below": "above", "at or below": "at or above", "above": "below", "at or above": "at or below"}[op]
    return (f"{THRESHOLD_EMPTY}: no value is {op} {right.this} — the computed values run from "
            f"{fmt(lo)} to {fmt(hi)}.")


def threshold_empty(diagnosis: list[str] | None) -> bool:
    return any(str(d).startswith(THRESHOLD_EMPTY) for d in diagnosis or [])


# --------------------------------------------------------------------------- #
# Does the SQL obey the grounding?
# --------------------------------------------------------------------------- #
def _comparisons(stmt) -> tuple[dict[str, set[str]], dict[str, set[int]], list[str]]:
    """(column → string literals, column → int literals, LIKE patterns) in the query."""
    strs: dict[str, set[str]] = {}
    ints: dict[str, set[int]] = {}
    likes: list[str] = []
    for cond in list(stmt.find_all(exp.EQ)) + list(stmt.find_all(exp.In)):
        if isinstance(cond, exp.In):
            col, _ = _unwrap(cond.this)
            lits = list(cond.expressions)
        else:
            col, _ = _unwrap(cond.left)
            lits = [cond.right]
            if col is None:
                col, _ = _unwrap(cond.right)
                lits = [cond.left]
        if col is None:
            continue
        for lit in lits:
            if isinstance(lit, exp.Literal):
                if lit.is_string:
                    strs.setdefault(col.name, set()).add(lit.this.upper())
                elif lit.this.lstrip("-").isdigit():
                    ints.setdefault(col.name, set()).add(int(lit.this))
    for like in stmt.find_all(exp.Like, exp.ILike):
        pat = like.expression
        if isinstance(pat, exp.Literal) and pat.is_string:
            likes.append(pat.this.upper())
    return strs, ints, likes


def coverage_check(sql: str, grounding: dict | None) -> tuple[str | None, list[str]]:
    """Every grounded filter must be applied. Returns (repair message, tables to
    add to the plan so a table holding the filter's column is available)."""
    filters = (grounding or {}).get("filters") or []
    stmt = _parse(sql)
    if stmt is None or not filters:
        return None, []
    strs, ints, likes = _comparisons(stmt)
    used = set(_aliases(stmt).values())
    missing, add_tables = [], []
    for f in filters:
        if f["kind"] == "geography":
            cols = ("district_code", "district") if f["level"] == "district" else ("state_code", "state")
            if any(set(f["codes"]) <= ints.get(c, set()) for c in cols):
                continue
        elif f["kind"] == "value":
            alts = f.get("alts") or [{"column": f["column"], "values": f["values"], "tables": f.get("tables", [])}]
            if any({v.upper() for v in a["values"]} & strs.get(a["column"], set()) for a in alts):
                continue
            if not any(set(a["tables"]) & used for a in alts):
                add_tables.append(alts[0]["tables"][0] if alts[0]["tables"] else "")
        elif f["kind"] == "name":
            if any(f["values"][0] in p for p in likes):
                continue
        missing.append(f"- {f['mention']}: {f['sql']}")
    # A grounded filter must not be widened: on a grounded column, every value
    # compared must be one of the grounded values ("pending" ≠ PENDING + FAIL).
    allowed: dict[str, set[str]] = {}
    for f in filters:
        if f["kind"] == "value":
            for a in f.get("alts") or [{"column": f["column"], "values": f["values"]}]:
                allowed.setdefault(a["column"], set()).update(v.upper() for v in a["values"])
    for col, ok in allowed.items():
        extra = sorted(strs.get(col, set()) - ok)
        if extra and strs.get(col, set()) & ok:
            missing.append(f"- {col}: use exactly {', '.join(repr(v) for v in sorted(ok))} — remove "
                           f"{', '.join(repr(v) for v in extra)} (the user did not ask for them)")
    if not missing:
        return None, []
    msg = ("THE QUERY DOES NOT MATCH THE FILTERS VERIFIED FOR THIS QUESTION — apply each exactly (they "
           "override any other reading of the question):\n" + "\n".join(missing))
    if add_tables:
        msg += ("\nNone of the tables you used has the column for a filter above; query a table that has "
                f"it: {', '.join(t for t in add_tables if t)}.")
    return msg, [t for t in add_tables if t]


def _asked(value: str, text: str) -> bool:
    """Does the user's text mention this stored value (or the meaning of this code)?"""
    from app.graph.grounding import _glossary_pairs

    v = P.singular(P._norm(value))
    words = P._norm(text).split()
    grams = {P.singular(" ".join(words[i:i + n])) for n in (1, 2, 3) for i in range(len(words) - n + 1)}
    if v in grams or any(g and (g in v.split() or v in g) for g in grams if len(g) >= 4):
        return True
    import difflib

    if any(difflib.SequenceMatcher(None, g, v).ratio() >= 0.8 for g in grams if len(g) >= 4):
        return True
    meanings = [P.singular(P._norm(m)) for _, code, m in _glossary_pairs() if code == value]
    return any(m in grams for m in meanings)


def unasked_check(sql: str, text: str, grounding: dict | None) -> str | None:
    """A literal filter on a categorical column that the user never asked for and
    the grounding did not produce (e.g. facility_ownership_desc = 'Government'
    added to an AIIMS question) changes the answer silently."""
    stmt = _parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables or stmt.args.get("where") is None:
        return None
    grounded_cols = {a["column"] for f in (grounding or {}).get("filters") or [] for a in f.get("alts") or []}
    aliases = _aliases(stmt)
    extra = []
    where = stmt.args["where"]
    for cond in list(where.find_all(exp.EQ)) + list(where.find_all(exp.In)):
        col, _ = _unwrap(cond.this if isinstance(cond, exp.In) else cond.left)
        lits = ([v for e in cond.expressions for v in _string_lits(e)] if isinstance(cond, exp.In)
                else _string_lits(cond.right))
        if col is None or not lits or col.name in grounded_cols:
            continue
        key = _column_table(col, aliases, tables)
        if not key or not ((tables[key].get("text", {}).get(col.name) or {}).get("values")):
            continue
        if not any(_asked(v, text) for v in lits):
            extra.append(cond.sql(dialect="bigquery"))
    if not extra:
        return None
    return ("FILTERS THE USER DID NOT ASK FOR: " + "; ".join(extra[:3]) +
            ". Remove them — they silently change the answer. Keep only conditions the question or the "
            "GROUNDED FILTERS call for.")


# --------------------------------------------------------------------------- #
# Joins that silently drop rows
# --------------------------------------------------------------------------- #
_coverage_cache: dict[tuple[str, str, str, str], tuple[int, int]] = {}


def _key_coverage(bq, a: str, acol: str, b: str, bcol: str) -> tuple[int, int] | None:
    """(distinct keys of a.acol found in b.bcol, distinct keys of a.acol) — cached."""
    ck = (a, acol, b, bcol)
    if ck not in _coverage_cache:
        s = get_settings()
        res = bq.run_select(
            f"SELECT COUNTIF(y.k IS NOT NULL) AS hit, COUNT(*) AS n FROM "
            f"(SELECT DISTINCT CAST(`{acol}` AS STRING) AS k FROM {s.table_ref(a)}) x LEFT JOIN "
            f"(SELECT DISTINCT CAST(`{bcol}` AS STRING) AS k FROM {s.table_ref(b)}) y ON x.k = y.k")
        if not res.ok or not res.rows:
            return None
        _coverage_cache[ck] = (int(res.rows[0].get("hit") or 0), int(res.rows[0].get("n") or 0))
    return _coverage_cache[ck]


def join_check(sql: str, bq) -> tuple[str | None, list[str]]:
    """INNER JOINs between two base tables: a join that only fetches columns the
    driving table already has is redundant (repair); a needed join that keeps few
    of the driving table's keys gets a caveat for the answer."""
    stmt = _parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables:
        return None, []
    keys = _key_by_table()
    alias_of: dict[str, str] = {}
    for t in stmt.find_all(exp.Table):
        k = keys.get(t.name.lower())
        if k:
            alias_of[(t.alias or t.name).lower()] = k
    caveats: list[str] = []
    for join in stmt.find_all(exp.Join):
        target = join.this
        if not isinstance(target, exp.Table) or (join.side or "").upper() in ("LEFT", "RIGHT", "FULL"):
            continue
        b_alias = (target.alias or target.name).lower()
        b = alias_of.get(b_alias)
        on = join.args.get("on")
        if not b or on is None or b == "state_district_master":
            continue  # the master is a lookup: covered by fan-out/lint checks
        pair = None
        for eq in on.find_all(exp.EQ):
            l, r = _unwrap(eq.left)[0], _unwrap(eq.right)[0]
            if l is None or r is None:
                continue
            if (r.table or "").lower() == b_alias:
                l, r = r, l
            if (l.table or "").lower() == b_alias and alias_of.get((r.table or "").lower()):
                pair = (alias_of[(r.table or "").lower()], r.name, l.name)
                break
        if not pair:
            continue
        a, acol, bcol = pair
        used = {c.name for c in stmt.find_all(exp.Column) if (c.table or "").lower() == b_alias
                and not (c.find_ancestor(exp.Join) is join)}
        a_cols = set((tables.get(a) or {}).get("columns", {}))
        cov = _key_coverage(bq, a, acol, b, bcol)
        pct = f"{100 * cov[0] / cov[1]:.0f}%" if cov and cov[1] else "an unknown share"
        if used and used <= a_cols:
            return (f"UNNECESSARY JOIN THAT DROPS ROWS: {a} already has {', '.join(sorted(used))}, but the query "
                    f"joins {b} to get it. The INNER JOIN on {acol} = {bcol} keeps only {pct} of {a}'s "
                    f"{acol} values, so most rows silently disappear. Remove the join and use {a}'s own "
                    f"columns."), []
        if cov and cov[1] and cov[0] < 0.9 * cov[1]:
            caveats.append(f"Only {pct} of the {acol} values in {a} also appear in {b}, so this answer "
                           f"covers just those.")
    return None, caveats


def _sum_measures() -> dict[str, list[str]]:
    """Per table, the SUM(...) measures the governance names (table blurbs)."""
    from app.graph.governance import TABLE_BLURBS

    return {t: re.findall(r"SUM\((\w+)\)", b) for t, b in TABLE_BLURBS.items() if "SUM(" in b}


def measure_check(sql: str) -> str | None:
    """COUNT(*) on a table whose rows are already aggregates (scan_pay rows carry
    facility_count) counts rows, not events: the governance measure is SUM(col).
    COUNT(DISTINCT id) — counting entities — is left alone."""
    stmt = _parse(sql)
    if stmt is None:
        return None
    aliases = _aliases(stmt)
    sums = _sum_measures()
    used = set(aliases.values())
    summed = {c.name.lower() for s in stmt.find_all(exp.Sum) for c in s.find_all(exp.Column)}
    for cnt in stmt.find_all(exp.Count):
        if isinstance(cnt.this, exp.Distinct):
            continue
        for t in used:
            measures = [m for m in sums.get(t, []) if re.search(r"count", m)]
            if measures and not summed & {m.lower() for m in sums.get(t, [])}:
                return (f"WRONG MEASURE: each row of {t} is already an aggregate, so COUNT(*) counts rows, not "
                        f"events. Use SUM({measures[0]}) for the number (COUNT(DISTINCT <id>) only when the "
                        f"question counts distinct facilities/entities).")
    return None


_COUNT_Q_RE = re.compile(r"\bhow many\b|\bhow much\b|\bnumber of\b|(?<!of )(?<!of the )\btotal\b|\bcount\b|"
                         r"kitne|kitni|kitna|"
                         r"कितने|कितनी|कितना|कुल|संख्या", re.I)
_BREAKDOWN_Q_RE = re.compile(
    r"\bby\b|\bper\b|\beach\b|\bevery\b|-?wise\b|\bwhich\b|\btop\b|\bmost\b|\bleast\b|\bhighest\b|\blowest\b|"
    r"\bbest\b|\bworst\b|\brank|break ?down|\bsplit\b|distribution|\bacross\b|compar|\bvs\.?\b|versus|trend|"
    r"over time|daily|weekly|monthly|quarterly|yearly|annually|\blist\b|\beach\b|\bhar\b|pratyek|alag|"
    r"\bwhat\s+(?!is\b|was\b|does\b|has\b)\w{2,}s\b|\bkaun\s*se\b|\bkin\b|कौन से|किन|"
    r"हर|प्रति|प्रत्येक|अलग|वार", re.I)


def breakdown_check(sql: str, question: str, clar_text: str = "") -> str | None:
    """'How many …?' with no breakdown asked is ONE total: a GROUP BY the user
    didn't ask for splits the answer into rows (same idea as an invented period)."""
    text = f"{question} {clar_text}"
    if not _COUNT_Q_RE.search(question) or _BREAKDOWN_Q_RE.search(text):
        return None
    stmt = _parse(sql)
    if stmt is None:
        return None
    top = stmt if isinstance(stmt, exp.Select) else stmt.find(exp.Select)
    if top is None or not top.args.get("group"):
        return None
    return ("INVENTED BREAKDOWN: the user asked for one total (no 'by', 'per', 'each' or ranking), but the "
            "query groups the result into rows. Remove GROUP BY and the grouping columns; return a single "
            "total that keeps every filter (all the requested states/values together).")

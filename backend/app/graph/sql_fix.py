"""Deterministic SQL repairs — fix mechanical mistakes in code, not by retrying the model.

A check that finds a problem normally sends the query back to the model with an
instruction. Small models often repeat the mistake (or make a new one), so when
the fix is mechanical and provably safe, code applies it directly before the
checks run. Each fixer must be:

  * generic   — driven by the data profile and live data, never by a table name;
  * proven    — applied only after a data check shows it cannot change the
                answer except by removing the duplication it fixes;
  * silent on failure — if anything is uncertain, leave the SQL unchanged and
                let the normal checks and repair loop handle it.

Fixers
------
dedupe_lookup_joins
    A table joined on columns that do not identify one row (e.g. the district
    list joined on state_code: one row per district) — whether it is the joined
    table or the FROM table the others join onto — repeats rows and inflates
    totals. If every column the query uses from that table is determined by the
    join columns (state_name by state_code), the table is replaced by
    `(SELECT DISTINCT <join cols + used cols> FROM table) AS same_alias`,
    which returns exactly one row per key — the answer the user meant.

raise_unasked_limit
    "Which states are below 20%?" must list every such state, but models add
    LIMIT 10–15 out of habit and the answer is silently cut short. When the
    user asked for no top/bottom N or ranking, a small outer LIMIT is raised to
    a safe ceiling (LIMIT_CEILING) instead.

fix_missing_cte_column (driven by a database error)
    "Name state_code not found inside dab": the outer query uses a column the
    CTE did not select. If the CTE reads a table that has the column, and the
    column is determined by the CTE's GROUP BY keys (checked live: each
    district has one state), it is added to the CTE's SELECT and GROUP BY —
    totals cannot change.

window_where_to_qualify (driven by a database error)
    "Analytic function not allowed in WHERE": a condition on a window function
    (share = x / SUM(x) OVER () < 20) belongs in QUALIFY, which runs after it.

cte_alias_refs
    `FROM cte AS dr` followed by `(SELECT x FROM dr)` in a subquery: BigQuery
    reads `dr` as a missing table. An alias used as a table name, where the
    alias belongs to a CTE and no CTE or table has that name, is renamed to
    the CTE it stands for.
"""
from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp

from app.config import get_settings
from app.graph import sql_verify as V
from app.semantic import probe_cache
from app.semantic import profile as P

logger = logging.getLogger(__name__)

_fd_cache: dict[tuple, bool] = {}


def _determined_by(bq, key: str, by: tuple[str, ...], used: tuple[str, ...]) -> bool:
    """True when each `by` value has exactly one combination of `used` values."""
    extra = tuple(c for c in used if c not in by)
    if not extra:
        return True
    ck = (key, by, extra)
    if ck not in _fd_cache and (hit := probe_cache.get("determined", ck)) is not None:
        _fd_cache[ck] = bool(hit)
    if ck not in _fd_cache:
        ref = get_settings().table_ref(key)
        by_sql = ", ".join(f"`{c}`" for c in by)
        val = ', "|", '.join(f"IFNULL(CAST(`{c}` AS STRING), '~')" for c in extra)
        res = bq.run_select(
            f"SELECT COUNT(*) AS bad FROM (SELECT {by_sql}, COUNT(DISTINCT CONCAT({val})) AS d "
            f"FROM {ref} GROUP BY {by_sql}) WHERE d > 1")
        if not res.ok or not res.rows:
            return False
        _fd_cache[ck] = int(res.rows[0].get("bad") or 0) == 0
        probe_cache.put("determined", ck, _fd_cache[ck])
    return _fd_cache[ck]


def dedupe_lookup_joins(sql: str, bq) -> tuple[str, list[str]]:
    stmt = V._parse(sql)
    tables = P.get_profile().get("tables", {})
    if stmt is None or not tables or not list(stmt.find_all(exp.Join)):
        return sql, []
    keys = V._key_by_table()
    notes: list[str] = []
    for t in list(stmt.find_all(exp.Table)):
        key = keys.get(t.name.lower())
        if not key:
            continue
        alias = (t.alias or t.name).lower()
        # The table can be the joined one (… JOIN master m ON …) or the FROM table
        # that others join onto (FROM master m JOIN cte ON m.state_code = cte.state_code).
        parent = t.parent
        if isinstance(parent, exp.Join) and parent.args.get("on") is not None:
            ons = [parent.args["on"]]
            join = parent
        elif isinstance(parent, exp.From) and isinstance(parent.parent, exp.Select):
            joins = parent.parent.args.get("joins") or []
            ons = [j.args["on"] for j in joins if j.args.get("on") is not None]
            join = parent
        else:
            continue
        on_cols = tuple(sorted({c.name for on in ons for c in on.find_all(exp.Column)
                                if (c.table or "").lower() == alias}))
        if not on_cols:
            continue
        nd = V._is_unique(bq, key, on_cols)
        if not nd or nd[1] >= nd[0]:
            continue  # already one row per key
        known = set((tables.get(key) or {}).get("columns") or {})
        # An unqualified column in the same SELECT as the join could belong to this
        # table, which makes the rewrite unsafe. (Columns inside other CTEs or
        # subqueries read their own tables and do not matter.)
        scope = join.find_ancestor(exp.Select)
        if scope is None or any(not c.table and c.name in known and c.find_ancestor(exp.Select) is scope
                                for c in scope.find_all(exp.Column)):
            continue
        used = tuple(sorted({c.name for c in stmt.find_all(exp.Column) if (c.table or "").lower() == alias}
                            | set(on_cols)))
        if not _determined_by(bq, key, on_cols, used):
            continue
        ref = get_settings().table_ref(key)
        sub = sqlglot.parse_one(
            f"SELECT * FROM (SELECT DISTINCT {', '.join(used)} FROM {ref}) AS {t.alias or t.name}",
            read="bigquery").args["from"].this
        t.replace(sub)
        notes.append(f"{key}: joined on {', '.join(on_cols)} → one row per key")
    if not notes:
        return sql, []
    return stmt.sql(dialect="bigquery", pretty=True), notes


def cte_alias_refs(sql: str, bq=None) -> tuple[str, list[str]]:
    stmt = V._parse(sql)
    if stmt is None:
        return sql, []
    ctes = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
    if not ctes:
        return sql, []
    alias_to_cte = {t.alias.lower(): t.name for t in stmt.find_all(exp.Table)
                    if t.alias and t.name.lower() in ctes}
    notes: list[str] = []
    for t in stmt.find_all(exp.Table):
        n = t.name.lower()
        if not t.db and not t.alias and n in alias_to_cte and n not in ctes:
            notes.append(f"{t.name} → {alias_to_cte[n]}")
            t.set("this", exp.to_identifier(alias_to_cte[n]))
    if not notes:
        return sql, []
    return stmt.sql(dialect="bigquery", pretty=True), notes


LIMIT_CEILING = 500
_RANKING_RE = re.compile(
    r"\b(top|bottom|highest|lowest|most|least|best|worst|largest|smallest|biggest|leading|lagging|"
    r"maximum|minimum|max|min|rank(ed|ing)?|first|sabse|zyada|kam)\b|सबसे|शीर्ष",
    re.IGNORECASE)


def raise_unasked_limit(sql: str, bq=None, question: str = "") -> tuple[str, list[str]]:
    if not question or _RANKING_RE.search(question):
        return sql, []
    stmt = V._parse(sql)
    limit = stmt.args.get("limit") if stmt is not None else None
    try:
        n = int(limit.expression.name) if limit is not None else None
    except (AttributeError, ValueError):
        return sql, []
    if n is None or n >= LIMIT_CEILING:
        return sql, []
    limit.set("expression", exp.Literal.number(LIMIT_CEILING))
    return stmt.sql(dialect="bigquery", pretty=True), [f"LIMIT {n} → {LIMIT_CEILING} (no top/bottom N asked)"]


_NOT_FOUND_RE = re.compile(r"Name (\w+) not found inside (\w+)")


def fix_missing_cte_column(sql: str, error: str, bq) -> tuple[str, list[str]]:
    m = _NOT_FOUND_RE.search(error or "")
    stmt = V._parse(sql) if m else None
    if stmt is None:
        return sql, []
    col, alias = m.group(1), m.group(2).lower()
    tables = P.get_profile().get("tables", {})
    keys = V._key_by_table()
    # alias → CTE name (an alias of a CTE reference, or the CTE's own name)
    cte_name = next((t.name for t in stmt.find_all(exp.Table) if (t.alias or t.name).lower() == alias), None)
    cte = next((c for c in stmt.find_all(exp.CTE) if cte_name and c.alias_or_name.lower() == cte_name.lower()), None)
    sel = cte.this if cte is not None else None
    if not isinstance(sel, exp.Select):
        return sql, []
    # a base table inside the CTE that has the column
    src = None
    for t in sel.find_all(exp.Table):
        key = keys.get(t.name.lower())
        if key and col in ((tables.get(key) or {}).get("columns") or {}):
            src = (t, key)
            break
    if src is None:
        return sql, []
    t, key = src
    group = sel.args.get("group")
    if group is not None:
        gcols = []
        for g in group.expressions:
            if isinstance(g, exp.Column):
                gcols.append(g.name)
            elif isinstance(g, exp.Literal) and g.is_int:  # GROUP BY 1
                proj = sel.expressions[int(g.name) - 1]
                inner = proj.this if isinstance(proj, exp.Alias) else proj
                if not isinstance(inner, exp.Column):
                    return sql, []
                gcols.append(inner.name)
            else:
                return sql, []
        if not gcols or not _determined_in_cte(bq, stmt, sel, col, t.alias or t.name):
            return sql, []
    qual = t.alias or t.name
    sel.select(exp.column(col, table=qual), copy=False)
    if group is not None:
        group.append("expressions", exp.column(col, table=qual))
    return stmt.sql(dialect="bigquery", pretty=True), [f"added {col} to {cte_name}"]


def _determined_in_cte(bq, stmt, sel, col: str, qual: str) -> bool:
    """Proof on the CTE's OWN rows (its joins and WHERE): does every group of its
    GROUP BY have exactly one value of `col`? Then adding it cannot change totals."""
    probe = sel.copy()
    group = probe.args["group"]
    probe.set("expressions", [g.copy() if not (isinstance(g, exp.Literal) and g.is_int)
                              else (sel.expressions[int(g.name) - 1].this.copy()
                                    if isinstance(sel.expressions[int(g.name) - 1], exp.Alias)
                                    else sel.expressions[int(g.name) - 1].copy())
                              for g in group.expressions]
              + [exp.alias_(exp.Count(this=exp.Distinct(expressions=[exp.column(col, table=qual)])), "d__")])
    probe.set("group", exp.Group(expressions=[e.this.copy() if isinstance(e, exp.Alias) else e.copy()
                                              for e in probe.expressions[:-1]]))
    for k in ("having", "order", "limit"):
        probe.set(k, None)
    with_ = stmt.args.get("with")
    body = f"SELECT COUNT(*) AS bad FROM ({probe.sql(dialect='bigquery')}) WHERE d__ > 1"
    res = bq.run_select((with_.sql(dialect="bigquery") + " " if with_ is not None else "") + body)
    return bool(res.ok and res.rows) and int(res.rows[0].get("bad") or 0) == 0


_WINDOW_IN_WHERE_RE = re.compile(r"Analytic function not allowed in WHERE", re.I)


def window_where_to_qualify(sql: str, error: str, bq=None) -> tuple[str, list[str]]:
    """'Analytic function not allowed in WHERE': `WHERE SUM(x) OVER () …` is filtered
    after window functions run, which is what QUALIFY is for. Each WHERE condition
    holding a window function moves to QUALIFY (BigQuery needs a WHERE, GROUP BY or
    HAVING beside QUALIFY, so `WHERE TRUE` stays when nothing else is left)."""
    if not _WINDOW_IN_WHERE_RE.search(error or ""):
        return sql, []
    stmt = V._parse(sql)
    if stmt is None:
        return sql, []
    moved = 0
    for sel in list(stmt.find_all(exp.Select)):
        where = sel.args.get("where")
        if where is None:
            continue
        conds = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
        win = [c for c in conds if c.find(exp.Window)]
        if not win:
            continue
        rest = [c for c in conds if c not in win]
        old_q = sel.args.get("qualify")
        q = exp.and_(*([old_q.this] if old_q is not None else []), *[c.copy() for c in win])
        sel.set("qualify", exp.Qualify(this=q))
        keep = rest or ([] if sel.args.get("group") or sel.args.get("having") else [exp.true()])
        sel.set("where", exp.Where(this=exp.and_(*[c.copy() for c in keep])) if keep else None)
        moved += len(win)
    if not moved:
        return sql, []
    return stmt.sql(dialect="bigquery", pretty=True), [f"moved {moved} window condition(s) to QUALIFY"]


ERROR_FIXERS = (fix_missing_cte_column, window_where_to_qualify)


def fix_from_error(sql: str, error: str, bq) -> tuple[str, list[str]]:
    """Repairs driven by a database error message; any failure leaves the SQL as it was."""
    for fixer in ERROR_FIXERS:
        try:
            new, notes = fixer(sql, error, bq)
            if notes:
                return new, notes
        except Exception:  # noqa: BLE001
            logger.warning("sql error-fixer %s failed", fixer.__name__, exc_info=True)
    return sql, []


FIXERS = (cte_alias_refs, dedupe_lookup_joins, raise_unasked_limit)


def autofix(sql: str, bq, question: str = "") -> tuple[str, list[str]]:
    """Apply every fixer; any failure leaves the SQL as it was."""
    notes: list[str] = []
    for fixer in FIXERS:
        try:
            sql, n = fixer(sql, bq, question) if fixer is raise_unasked_limit else fixer(sql, bq)
            notes += n
        except Exception:  # noqa: BLE001 - a fixer bug must never block an answer
            logger.warning("sql fixer %s failed", fixer.__name__, exc_info=True)
    return sql, notes

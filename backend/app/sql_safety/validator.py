"""SQL validation and safety layer (§4.4).

Sits between the LLM output and BigQuery. Independent of the system prompt: even
if the LLM ignores its instructions, this layer rejects anything that is not a
single read-only SELECT, and rejects any query that projects a PII column.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

# PII columns that must never be returned to a user. In the ABDM dataset,
# facility identity (name/id/address) is PUBLIC dashboard data and is allowed;
# the only patient-identifying column is `abha_address`, which is removed at the
# data-prep stage. This is a hard backstop in case a future refresh reintroduces
# it (or any obviously patient-identifying column). Matched case-insensitively.
PII_COLUMNS = {
    "abha_address",
    # who created / last edited a bridge record: a person or account identifier
    # nobody needs for adoption analysis (guardrail G5)
    "created_by",
    "updated_by",
}

# Functions that reach outside the dataset or the query (guardrail G4).
_FORBIDDEN_FUNCS = re.compile(r"^(external_query|session_user|ml\.|vector_search|ai\.|obj\.|keys\.|"
                              r"aead\.|deterministic_|kms)", re.I)

# Statement types that are categorically rejected even if somehow parsed.
_FORBIDDEN_EXPR = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.Command,  # TRUNCATE, GRANT, COPY, etc. parse as Command
)


@dataclass
class ValidationResult:
    ok: bool
    reason: str | None = None
    pii_hit: list[str] = field(default_factory=list)


def validate_sql(sql: str, *, user_query: bool = True) -> ValidationResult:
    """Reject anything but one read-only SELECT. With user_query (every query
    written for a user's question) also enforce guardrails G3–G5: only the
    configured tables, no SELECT * on a table, no blocked columns or outside
    functions. Internal code (profile, schema read) passes user_query=False."""
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return ValidationResult(ok=False, reason="Empty query.")

    # Parse (BigQuery dialect). Reject multi-statement input.
    try:
        statements = sqlglot.parse(sql, read="bigquery")
    except Exception as exc:  # noqa: BLE001
        return ValidationResult(ok=False, reason=f"Could not parse SQL: {exc}")

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return ValidationResult(
            ok=False, reason="Only a single SELECT statement is permitted."
        )

    stmt = statements[0]

    # Root must be a SELECT (or a WITH ... SELECT / set operation over SELECTs).
    if isinstance(stmt, _FORBIDDEN_EXPR):
        return ValidationResult(
            ok=False, reason=f"Non-SELECT statement rejected: {type(stmt).__name__}."
        )
    if not _is_read_only_select(stmt):
        return ValidationResult(
            ok=False, reason="Only read-only SELECT queries are permitted."
        )

    # Defence in depth: reject if any write keyword appears anywhere in the tree.
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_EXPR):
            return ValidationResult(
                ok=False,
                reason=f"Embedded non-SELECT operation rejected: {type(node).__name__}.",
            )

    if not user_query:
        return ValidationResult(ok=True)

    scope = _scope_problem(stmt)
    if scope:
        return ValidationResult(ok=False, reason=scope)

    # PII column scan across all referenced column names.
    hits = sorted(
        {
            col.name.lower()
            for col in stmt.find_all(exp.Column)
            if col.name and col.name.lower() in PII_COLUMNS
        }
    )
    # Also catch aliased projections like `SELECT abha_address AS a`.
    for alias in stmt.find_all(exp.Alias):
        inner = alias.this
        if isinstance(inner, exp.Column) and inner.name.lower() in PII_COLUMNS:
            hits.append(inner.name.lower())

    hits = sorted(set(hits))
    if hits:
        return ValidationResult(
            ok=False,
            reason=f"Query references PII column(s): {', '.join(hits)}.",
            pii_hit=hits,
        )

    return ValidationResult(ok=True)


def _is_read_only_select(stmt: exp.Expression) -> bool:
    if isinstance(stmt, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return True
    # WITH ... SELECT
    if isinstance(stmt, exp.With):
        return _is_read_only_select(stmt.this)
    # Subquery wrapper
    if isinstance(stmt, exp.Subquery):
        return _is_read_only_select(stmt.this)
    return False


def _scope_problem(stmt: exp.Expression) -> str | None:
    """Guardrails G3/G4 on a user query: allowed tables only, no SELECT * from
    a table (whole-table dump), no functions that reach outside the query."""
    from app.config import get_settings

    s = get_settings()
    allowed = {t.lower() for t in s.table_map.values()}
    ctes = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
    for t in stmt.find_all(exp.Table):
        name = (t.name or "").lower()
        if not name or name in ctes and not t.args.get("db"):
            continue
        db, cat = (t.args.get("db"), t.args.get("catalog"))
        db = db.name.lower() if db is not None else ""
        cat = cat.name.lower() if cat is not None else ""
        if "information_schema" in (name, db) or name.startswith("__") or name not in allowed:
            return "Only the ABDM adoption tables can be queried."
        if (db and db != s.bq_dataset.lower()) or (cat and cat != s.gcp_project.lower()):
            return "Only the ABDM adoption tables can be queried."
    for sel in stmt.find_all(exp.Select):
        if not any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
                   for e in sel.expressions):
            continue
        src = sel.args.get("from")
        tbl = src.this if src is not None else None
        if isinstance(tbl, exp.Table) and (tbl.name or "").lower() not in ctes:
            return "Whole-table queries (SELECT *) are not allowed; select the columns needed."
        for j in sel.args.get("joins") or []:
            if isinstance(j.this, exp.Table) and (j.this.name or "").lower() not in ctes:
                return "Whole-table queries (SELECT *) are not allowed; select the columns needed."
    for f in stmt.find_all(exp.Anonymous, exp.Func):
        name = f.name if isinstance(f, exp.Anonymous) else f.sql_name()
        full = f.sql(dialect="bigquery").split("(", 1)[0]
        if _FORBIDDEN_FUNCS.match(str(name or "")) or _FORBIDDEN_FUNCS.match(full):
            return "That function is not allowed in queries."
    return None

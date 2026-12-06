"""Domain lint for generated SQL — catches known WRONG-ANSWER patterns that the
safety validator doesn't (they're safe, just incorrect). Each finding is sent
back to the SQL step as a repair instruction, so smaller models that ignore a
GOVERNANCE.md warning still end up with the right query.
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

from app.config import get_settings


def lint_sql(sql: str) -> str | None:
    """Return a repair instruction if the SQL has a known wrong-answer pattern."""
    try:
        stmt = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001 - parse errors are the validator's/dry run's job
        return None
    master = get_settings().bq_state_district_master_table.lower()

    for join in stmt.find_all(exp.Join):
        target = join.this
        # A DISTINCT subquery over the master is the documented safe pattern.
        if not isinstance(target, exp.Table) or target.name.lower() != master:
            continue
        on = join.args.get("on")
        cols = {c.name.lower() for c in on.find_all(exp.Column)} if on else set()
        if "district_code" not in cols:
            return (
                "WRONG TOTALS: the query joins the raw state_district_master table without "
                "district_code. That table has ONE ROW PER DISTRICT, so joining on state_code "
                "alone repeats every fact row once per district and inflates every SUM/COUNT. "
                "Fix: either filter/group by the state_code column directly (no join), or join "
                "a de-duplicated state map: JOIN (SELECT DISTINCT state_code, state_name FROM "
                f"<{master} table>) m ON <fact>.state_code = m.state_code. Both state_code "
                "columns are INT64 — do not CAST them."
            )
    return None

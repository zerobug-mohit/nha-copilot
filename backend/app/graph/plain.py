"""Plain language for everything the user sees.

Officials should never see table names, column names or SQL fragments. The
model is told to write plainly, but small models slip, and several messages are
built in code from real identifiers (grounding labels, join caveats, empty-
result diagnosis). So every user-facing string passes through `plain()`:

  * fully qualified names (`project.dataset.table`) and table names / keys
    become a plain description of the data ("the ABHA ID creation data");
  * column names become everyday words (state_code → "state");
  * `col = 'X'` / `col IN ('A', 'B')` become "facility type: X" / "...: A, B";
  * technical parentheticals such as "(state_code = 10)" are dropped.

The vocabulary is built from the live schema and the data profile, so new
tables and columns are covered without editing this file; TABLE_PLAIN and
COLUMN_PLAIN only improve the wording.

Applied centrally: nodes.emit() (progress steps) and builder.stream_turn()
(clarify / confirm cards and the final answer). The SQL itself (shown on
request under "View query") and result data are left untouched.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

# table_map key -> how an official would name that data.
TABLE_PLAIN: dict[str, str] = {
    "facility_registry": "facility registry data",
    "professionals_registry": "health professional registration data",
    "top_indicators": "ABHA ID creation data",
    "linked_trend": "health-record linking data",
    "linked_facility": "facility–software link data",
    "scan_share": "Scan & Share data",
    "scan_pay": "Scan & Pay data",
    "state_district_master": "state and district list",
    "bridge_integrator": "software integrator data",
}

# Column wording where the generic rule (underscores → spaces) reads badly.
COLUMN_PLAIN: dict[str, str] = {
    "state_code": "state", "state_name": "state", "state_lgd_code": "state",
    "district_code": "district", "district_name": "district", "district_lgd_code": "district",
    "hfr_id": "facility ID", "hpr_id": "professional ID",
    "overall_count": "ABHA IDs created", "today_count": "daily count",
    "record_linked_count": "records linked", "registered_count": "registrations",
    "created_date": "date", "date_created": "date",
}

_ACRONYMS = {"id": "ID", "abha": "ABHA", "hfr": "HFR", "hpr": "HPR", "lgd": "LGD", "upi": "UPI"}


def column_words(col: str) -> str:
    """state_code → 'state'; payment_amount → 'payment amount'."""
    if col.lower() in COLUMN_PLAIN:
        return COLUMN_PLAIN[col.lower()]
    words = [w for w in col.split("_") if w]
    return " ".join(_ACRONYMS.get(w.lower(), w.lower()) for w in words) or col


@lru_cache(maxsize=1)
def _vocab() -> tuple[dict[str, str], dict[str, str]]:
    """({table identifier: plain}, {column name: plain}) from config, schema, profile."""
    tables: dict[str, str] = {}
    columns: dict[str, str] = {}
    try:
        from app.config import get_settings

        s = get_settings()
        for key, real in s.table_map.items():
            name = TABLE_PLAIN.get(key, column_words(key) + " data")
            tables[key] = name
            tables[real] = name
    except Exception:  # noqa: BLE001 - offline / misconfigured: keys only
        tables.update(TABLE_PLAIN)
    try:
        from app.db.schema import load_schemas

        for cols in (load_schemas() or {}).values():
            for col, _type in cols:
                columns[col] = column_words(col)
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.semantic.profile import get_profile

        for t in (get_profile().get("tables") or {}).values():
            for col in t.get("columns") or {}:
                columns.setdefault(col, column_words(col))
    except Exception:  # noqa: BLE001
        pass
    columns.update({c: w for c, w in COLUMN_PLAIN.items() if c in columns})
    return tables, columns


def reset_vocab() -> None:
    _vocab.cache_clear()


def _alt(names) -> str:
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


def plain(text: Any) -> Any:
    """Rewrite one user-facing string; non-strings are returned unchanged."""
    if not isinstance(text, str) or not text:
        return text
    tables, columns = _vocab()
    out = text

    # `project.dataset.table` or project.dataset.table
    out = re.sub(r"`?\b[\w-]+\.[\w-]+\.(\w+)\b`?",
                 lambda m: tables.get(m.group(1), m.group(0)) if m.group(1) in tables else m.group(0), out)

    if tables:
        alt = _alt(tables)
        # "the 'top_indicators' table" / "table healthid_top_indicators" / "top_indicators"
        out = re.sub(rf"\b(?:the\s+)?(?:table\s+)?[`'\"‘“]?\b({alt})\b[`'\"’”]?(?:\s+table)?\b",
                     lambda m: ("the " if re.match(r"(?i)the|table", m.group(0)) or
                                re.search(r"(?i)table$", m.group(0)) else "") + tables[m.group(1)],
                     out, flags=re.IGNORECASE)

    if columns:
        alt = _alt(columns)
        # Technical parentheticals: "(state_code = 10)", "(column: overall_count)"
        out = re.sub(rf"\s*\([^()]*\b(?:{alt})\b[^()]*[=<>][^()]*\)", "", out)
        # col IN ('A', 'B')  /  col = 'X'  /  col = 10
        out = re.sub(rf"\b({alt})\s+IN\s*\(([^()]*)\)",
                     lambda m: f"{columns[m.group(1)]}: {_values(m.group(2))}", out)
        out = re.sub(rf"\b({alt})\s*=\s*('(?:[^'\\]|\\.)*'|\"[^\"]*\"|[\w.-]+)",
                     lambda m: f"{columns[m.group(1)]}: {_values(m.group(2))}", out)
        # Quoted or back-ticked column names, any form: 'status', `counts`
        out = re.sub(rf"[`'\"‘“]({alt})[`'\"’”]", lambda m: columns[m.group(1)], out)
        # Bare snake_case column names (single plain words like 'status' are left alone)
        snake = [c for c in columns if "_" in c]
        if snake:
            out = re.sub(rf"\b({_alt(snake)})\b", lambda m: columns[m.group(1)], out)

    out = re.sub(r"\bthe the\b", "the", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(data|list) (?:data|table)\b", r"\1", out, flags=re.IGNORECASE)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


def _values(raw: str) -> str:
    vals = re.findall(r"'((?:[^'\\]|\\.)*)'|\"([^\"]*)\"|([\w.-]+)", raw)
    return ", ".join((a or b or c).replace("\\'", "'") for a, b, c in vals if (a or b or c))


def plain_all(obj: Any, skip: frozenset[str] = frozenset()) -> Any:
    """plain() every string inside a dict / list, except keys in `skip`."""
    if isinstance(obj, str):
        return plain(obj)
    if isinstance(obj, list):
        return [plain_all(x, skip) for x in obj]
    if isinstance(obj, dict):
        return {k: (v if k in skip else plain_all(v, skip)) for k, v in obj.items()}
    return obj


# Result keys that carry data or SQL, never shown as prose.
RESULT_RAW = frozenset({"sql", "columns", "rows", "chart", "execution_status", "action",
                        "session_id", "context_chips", "query_id", "page"})


def plain_result(result: dict) -> dict:
    return plain_all(result or {}, RESULT_RAW)

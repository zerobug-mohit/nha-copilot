"""Data profile — what is actually IN the 9 tables, read from BigQuery.

The pipeline used to know the data only through GOVERNANCE.md prose. That is
how "north east" became `state_name = 'North East'`: nothing told the model
which values really exist. The profile fixes that generically:

  * row count per table,
  * min/max of every DATE/DATETIME/TIMESTAMP column,
  * for every STRING column: its distinct count, and — when it is low
    cardinality (<= LOW_CARD distinct) — every value with its row count,
  * high-cardinality STRING columns (facility names, ids) are searched on
    demand with search_values() instead of being listed.

Built automatically from the live schema (no hand-maintained lists), cached to
a JSON file and refreshed after PROFILE_MAX_AGE_HOURS, so it follows the data
when LTI points the app at the full production tables.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings

logger = logging.getLogger(__name__)

LOW_CARD = 200
_DATE_TYPES = {"DATE", "DATETIME", "TIMESTAMP"}
_lock = threading.Lock()
_profile: dict | None = None
_pinned = False  # set_profile() (tests) bypasses disk/BigQuery


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def singular(text: str) -> str:
    """Crude English singular per word ('pharmacies' → 'pharmacy', 'doctors' → 'doctor')."""
    out = []
    for w in text.split():
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            w = w[:-1]
        out.append(w)
    return " ".join(out)


def stem(text: str) -> str:
    """Crude word-form stem per word ('successful' → 'success', 'failed' → 'fail',
    'pending' → 'pend', 'verified' → 'verifi'); for matching words to stored values."""
    out = []
    for w in singular(text).split():
        for suf in ("fully", "ful", "ness", "ing", "ed", "ure", "ly", "e"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.append(w)
    return " ".join(out)


def _path() -> Path:
    s = get_settings()
    return Path(s._resolve(s.data_profile_path))


def _q(col: str) -> str:
    return f"`{col}`"


def build_profile() -> dict:
    """Query BigQuery and build the profile (a few queries per table)."""
    from app.db.bigquery_client import get_bigquery_client
    from app.db.schema import load_schemas

    s = get_settings()
    bq = get_bigquery_client()
    schemas = load_schemas()
    tables: dict[str, dict] = {}
    for key, cols in schemas.items():
        ref = s.table_ref(key)
        strings = [c for c, t in cols if t == "STRING"]
        dates = [c for c, t in cols if t in _DATE_TYPES]
        parts = ["COUNT(*) AS __n"]
        parts += [f"APPROX_COUNT_DISTINCT({_q(c)}) AS d__{c}" for c in strings]
        parts += [f"CAST(MIN({_q(c)}) AS STRING) AS mn__{c}, CAST(MAX({_q(c)}) AS STRING) AS mx__{c}"
                  for c in dates]
        res = bq.run_select(f"SELECT {', '.join(parts)} FROM {ref}")
        if not res.ok or not res.rows:
            logger.warning("Profile stats failed for %s: %s", key, res.error)
            continue
        row = res.rows[0]
        info: dict = {"rows": int(row["__n"] or 0), "columns": dict(cols), "dates": {}, "text": {}}
        for c in dates:
            info["dates"][c] = [row.get(f"mn__{c}"), row.get(f"mx__{c}")]
        low = []
        for c in strings:
            d = int(row.get(f"d__{c}") or 0)
            info["text"][c] = {"distinct": d, "values": None}
            if 0 < d <= LOW_CARD:
                low.append(c)
        if low:
            union = " UNION ALL ".join(
                f"SELECT '{c}' AS col, {_q(c)} AS v, COUNT(*) AS n FROM {ref} GROUP BY 2" for c in low)
            vres = bq.run_select(f"SELECT col, v, n FROM ({union}) ORDER BY col, n DESC")
            if vres.ok:
                for r in vres.rows:
                    vals = info["text"][r["col"]].setdefault("values", None)
                    if vals is None:
                        info["text"][r["col"]]["values"] = vals = {}
                    vals["NULL" if r["v"] is None else str(r["v"])] = int(r["n"])
            else:
                logger.warning("Profile values failed for %s: %s", key, vres.error)
        tables[key] = info
    return {"built_at": time.time(), "dataset": f"{s.gcp_project}.{s.bq_dataset}", "tables": tables}


def get_profile(refresh: bool = False) -> dict:
    """The cached profile. Rebuilt when missing, stale or for another dataset.
    Returns {"tables": {}} if BigQuery is unreachable (offline tests)."""
    global _profile
    if _pinned:
        return _profile or {"tables": {}}
    s = get_settings()
    dataset = f"{s.gcp_project}.{s.bq_dataset}"
    max_age = s.data_profile_max_age_hours * 3600
    with _lock:
        if _profile is None and not refresh and _path().exists():
            try:
                _profile = json.loads(_path().read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                _profile = None
        fresh = (_profile and _profile.get("dataset") == dataset and _profile.get("tables")
                 and time.time() - _profile.get("built_at", 0) < max_age)
        if fresh and not refresh:
            return _profile
        try:
            built = build_profile()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Data profile build failed: %s", exc)
            built = None
        if built and built["tables"]:
            _profile = built
            try:
                _path().write_text(json.dumps(built, ensure_ascii=False), encoding="utf-8")
            except OSError as exc:
                logger.warning("Could not cache data profile: %s", exc)
        return _profile or {"tables": {}}


def set_profile(profile: dict | None) -> None:
    """Pin a profile (tests); None unpins and reloads normally."""
    global _profile, _pinned
    _profile, _pinned = profile, profile is not None


# ---------------------------------------------------------------- lookups

@dataclass
class ValueMatch:
    table: str
    column: str
    value: str
    rows: int
    score: float  # 1.0 exact (normalised), lower = fuzzy
    how: str      # exact | contains | fuzzy


def text_columns(table: str) -> dict[str, dict]:
    return (get_profile().get("tables", {}).get(table) or {}).get("text", {})


def values_of(table: str, column: str) -> dict[str, int] | None:
    return (text_columns(table).get(column) or {}).get("values")


def match_term(term: str, tables: list[str] | None = None, min_score: float = 0.82) -> list[ValueMatch]:
    """Find real low-cardinality values matching a phrase from the question.
    Exact (case/punctuation-insensitive) beats whole-word containment beats
    fuzzy (misspellings). Sorted best first."""
    t = _norm(term)
    if not t:
        return []
    ts = singular(t)
    out: list[ValueMatch] = []
    for key, info in get_profile().get("tables", {}).items():
        if tables and key not in tables:
            continue
        for col, meta in info.get("text", {}).items():
            for val, n in (meta.get("values") or {}).items():
                v = _norm(val)
                if not v:
                    continue
                if v == t or singular(v) == ts:
                    out.append(ValueMatch(key, col, val, n, 1.0, "exact"))
                elif len(t) >= 4 and stem(v) == stem(t):
                    out.append(ValueMatch(key, col, val, n, 0.95, "word form"))
                elif len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", v) and len(t) * 3 >= len(v):
                    out.append(ValueMatch(key, col, val, n, 0.9, "contains"))
                elif len(t) >= 4:
                    r = difflib.SequenceMatcher(None, t, v).ratio()
                    if r >= min_score:
                        out.append(ValueMatch(key, col, val, n, round(r * 0.88, 3), "fuzzy"))
    out.sort(key=lambda m: (-m.score, -m.rows))
    return out


def search_values(table: str, column: str, term: str, limit: int = 8) -> list[tuple[str, int]]:
    """Case-insensitive substring search in a (high-cardinality) column, live."""
    from app.db.bigquery_client import get_bigquery_client

    if column not in text_columns(table):
        return []
    safe = re.sub(r"[^\w\s\-&.]", "", term).strip().upper()
    if len(safe) < 3:
        return []
    ref = get_settings().table_ref(table)
    res = get_bigquery_client().run_select(
        f"SELECT {_q(column)} AS v, COUNT(*) AS n FROM {ref} "
        f"WHERE UPPER({_q(column)}) LIKE '%{safe}%' GROUP BY 1 ORDER BY n DESC LIMIT {int(limit)}")
    return [(r["v"], int(r["n"])) for r in res.rows] if res.ok else []


def catalog_text(tables: list[str], max_values: int = 40) -> str:
    """Compact 'what values exist' block for prompts, for the given tables.
    Geography name columns are skipped (resolved separately via LGD codes)."""
    prof = get_profile().get("tables", {})
    lines = []
    for key in dict.fromkeys(tables):
        info = prof.get(key)
        if not info:
            continue
        lines.append(f"### {key} ({info['rows']:,} rows)")
        for col, (lo, hi) in info.get("dates", {}).items():
            lines.append(f"- {col}: {lo} … {hi}")
        for col, meta in info.get("text", {}).items():
            if col in ("state_name", "district_name"):
                continue
            vals = meta.get("values")
            if vals:
                shown = list(vals.items())[:max_values]
                more = f" … (+{len(vals) - len(shown)} more)" if len(vals) > len(shown) else ""
                lines.append(f"- {col}: " + ", ".join(f"'{v}'" for v, _ in shown) + more)
            else:
                lines.append(f"- {col}: {meta.get('distinct', 0):,} distinct values (free text — search by name)")
    return "\n".join(lines)

"""Scoped slices of GOVERNANCE.md for the LangGraph pipeline.

GOVERNANCE.md stays the single source of truth (the legacy /chat/message
pipeline still sends it whole). For smaller models (e.g. Gemma 26B) the graph
sends each step ONLY the sections it needs, which keeps prompts short and the
model focused:

  understand / clarify : rules + table catalogue + "clarify when ambiguous"
  plan                 : table catalogue + join relationships
  write_sql            : rules + the chosen tables' sections + joins (if >1
                         table) + SQL conventions + live column types for
                         just those tables

Sections are found by their "## N." headings, so editing GOVERNANCE.md text
needs no code change. Adding a NEW table means adding it to TABLE_SECTIONS.
"""
from __future__ import annotations

import re
from functools import lru_cache

from app.nl_to_sql.prompt_builder import _load_governance

# table_map key -> GOVERNANCE.md section number holding that table's columns/rules.
TABLE_SECTIONS: dict[str, int] = {
    "facility_registry": 2,
    "professionals_registry": 3,
    "top_indicators": 4,
    "linked_trend": 5,
    "linked_facility": 6,
    "scan_share": 7,
    "scan_pay": 8,
    "state_district_master": 9,  # §9 part 1
    "bridge_integrator": 9,  # §9 part 2
}

# One-line descriptions used by the plan step's table picker (kept in code so a
# small model sees a crisp list; the authoritative detail is in GOVERNANCE.md).
TABLE_BLURBS: dict[str, str] = {
    "facility_registry": "facility registry (HFR): facility type, ownership, verification, address; count facilities with COUNT(DISTINCT hfr_id)",
    "professionals_registry": "health professionals (HPR) registrations by state/district/date/type (doctor/nurse/pharmacist); SUM(registered_count)",
    "top_indicators": "ABHA (health ID) creation by state/district/date; SUM(overall_count)",
    "linked_trend": "health-record linking per facility per day, by document type; SUM(record_linked_count)",
    "linked_facility": "facility <-> bridge (software) links and whether active",
    "scan_share": "Scan & Share transactions per facility per day; SUM(counts)",
    "scan_pay": "Scan & Pay transactions, payment amounts and status; SUM(facility_count) / SUM(payment_amount)",
    "state_district_master": "lookup: state/district code <-> name, estimated population",
    "bridge_integrator": "bridge / software-vendor reference: status, milestone, ownership, registered_on",
}

_HEADING_RE = re.compile(r"^## (\d+)\.", re.MULTILINE)


@lru_cache
def sections() -> dict[int, str]:
    """{section number: full text incl. heading} parsed from GOVERNANCE.md."""
    text = _load_governance()
    out: dict[int, str] = {}
    matches = list(_HEADING_RE.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[int(m.group(1))] = text[m.start() : end].strip().rstrip("-").strip()
    return out


@lru_cache
def preamble() -> str:
    """The intro paragraphs before §0 (role of the model)."""
    text = _load_governance()
    m = _HEADING_RE.search(text)
    return (text[: m.start()] if m else "").strip().rstrip("-").strip()


def _lookup_part(which: str) -> str:
    """§9 holds two tables; return just the requested part."""
    sec = sections().get(9, "")
    # Part 2 starts at the bridge table's bold heading line.
    idx = sec.find("**`", sec.find("JOIN FAN-OUT WARNING"))
    if idx == -1:
        return sec
    return sec[:idx].strip() if which == "state_district_master" else "## 9. Lookup tables (bridge)\n\n" + sec[idx:].strip()


def table_section(key: str) -> str:
    num = TABLE_SECTIONS.get(key)
    if num is None:
        return ""
    if num == 9:
        return _lookup_part(key)
    return sections().get(num, "")


def catalogue() -> str:
    """Compact table list for understanding/planning."""
    from app.config import get_settings

    s = get_settings()
    lines = ["AVAILABLE TABLES (key — what it holds):"]
    for key, blurb in TABLE_BLURBS.items():
        lines.append(f"- {key} [{s.table_map[key]}] — {blurb}")
    return "\n".join(lines)


def understanding_context() -> str:
    """Rules + table catalogue + coverage notes + when-to-clarify guidance."""
    sec = sections()
    return "\n\n".join(
        x for x in (preamble(), catalogue(), sec.get(1, ""), sec.get(12, "")) if x
    )


def planning_context() -> str:
    sec = sections()
    return "\n\n".join(x for x in (catalogue(), sec.get(1, ""), sec.get(10, "")) if x)


def sql_context(tables: list[str]) -> str:
    """Everything the SQL writer needs for the chosen tables — nothing more."""
    from app.db.schema import get_schema_text_for

    sec = sections()
    keys = [t for t in tables if t in TABLE_SECTIONS]
    parts = [preamble(), sec.get(0, "")]
    seen: set[str] = set()
    for k in keys:
        body = table_section(k)
        if body and body not in seen:
            parts.append(body)
            seen.add(body)
    # The master lookup is needed whenever names for state/district codes are shown.
    if "state_district_master" not in keys:
        parts.append(table_section("state_district_master"))
    fact_keys = [k for k in keys if k != "state_district_master"]
    if len(fact_keys) > 1:
        parts.append(sec.get(10, ""))
    else:
        # Single table: still give the per-table date ranges (end of §10).
        s10 = sec.get(10, "")
        i = s10.find("**Confirmed date ranges")
        if i != -1:
            parts.append(s10[i:])
    parts.append(sec.get(11, ""))
    parts.append(get_schema_text_for(keys + ["state_district_master"]))
    return "\n\n".join(p for p in parts if p)


def coded_values() -> str:
    """The 'Confirmed categorical values' glossary at the end of §11 (what the
    codes mean: 'G' = Government, 'd' = Doctor…), for the grounding step."""
    s11 = sections().get(11, "")
    i = s11.find("**Confirmed categorical values")
    return s11[i:].strip() if i != -1 else ""


def regions() -> dict[str, dict]:
    """The '**Standard regions' block of §11 → {normalised name or alias:
    {"name", "states"}}. Region membership is a fact in the doc, not a guess."""
    s11 = sections().get(11, "")
    i = s11.find("**Standard regions")
    if i == -1:
        return {}
    out: dict[str, dict] = {}
    body = re.sub(r"\n\s+", " ", s11[i:])  # join wrapped list lines
    for m in re.finditer(r"^- ([^(:\n]+?)\s*(?:\(also: ([^)]*)\))?:\s*([^\n]+)$", body, re.M):
        name, aliases, states = m.group(1).strip(), m.group(2) or "", m.group(3)
        entry = {"name": name, "states": [x.strip() for x in states.split(",") if x.strip()]}
        for n in [name] + aliases.split(","):
            key = _region_key(n)
            if key:
                out[key] = entry
    return out


def _region_key(name: str) -> str:
    """'North-East', 'north eastern states', 'Northeast India' → 'northeast'."""
    t = re.sub(r"[^a-z ]", " ", name.lower())
    t = re.sub(r"\b(india|indian|states?|region|the|of|ke|mein|rajya)\b", " ", t)
    t = re.sub(r"ern\b", "", t)  # eastern → east
    return re.sub(r"\s+", "", t)


def full_size_chars() -> int:
    return len(_load_governance())

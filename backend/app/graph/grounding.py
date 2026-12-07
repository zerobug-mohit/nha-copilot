"""Grounding — tie every restricting phrase in the question to REAL data values.

Why: a small model writes `state_name = 'North East'` or `facility_ownership =
'Government'` because nothing tells it which values exist. Instead of a prompt
rule per case, value choice becomes a *selection* from what is really in the
tables (app/semantic/profile.py), and the selection is verified in code:

  1. candidates (deterministic): phrases that match real low-cardinality values
     (case-insensitive, plural-insensitive, misspelt) or a code's meaning from
     the GOVERNANCE.md glossary ("doctors" → hpr_type 'd', "government" →
     facility_ownership 'G');
  2. map (one LLM call, simple per-kind lists): places → member states from the
     real state list; categories → stored values; names → a search phrase;
  3. verify (deterministic): every value must exist in the profile (names: a
     live search must find them). Generic completeness checks — a place the
     user named that was neither resolved nor grounded gets a focused "which
     states make up X?" call, then a question; a filter that covers ~all states
     is dropped. What still can't be verified becomes a clarifying question
     showing the closest REAL values — the tool asks only when the data itself
     leaves it unsure.

Output: {"filters", "ambiguities", "notes"}. Filters go to plan/SQL as exact
WHERE fragments and onto the confirm card ("north east → 8 states: Assam, …").
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache

from app.graph import governance
from app.graph.governance import coded_values
from app.semantic import profile as P

logger = logging.getLogger(__name__)

_GEO_TEXT_COLS = {"state_name", "district_name"}
# Identifier-like columns: never offered to the model (noise).
_ID_COL_RE = re.compile(r"(^|_)(id|code)$|client_id|service_id|hfr_id|hip_id|hosp_id")
# Free-text name columns (searched live; some are low-cardinality in small tables).
_NAME_COLS = {"facility_name", "hospital_name", "partner_name", "bridge_name", "production_name",
              "dashboard_display_name"}
# Words naming products/measures/tables: never filters, never worth a note.
_MEASURE_RE = re.compile(r"abha|health id|scan|share|pay|transaction|record|link|facilit|professional|"
                         r"registr|bridge|integrator|count|number|total|amount", re.IGNORECASE)
# The user's "geography" that means no filter (nationwide, or a breakdown dimension).
_NO_PLACE_RE = re.compile(r"^\s*$|^\W*(all|whole|entire|pan)?[\s-]*india\b|\ball\b|national|country|every|each|"
                          r"\bany\b|none|"
                          r"not specified|unspecified|n/?a\b|wise|\bby (state|district)|^(states?|districts?)$|"
                          # a default or a ranking is not a place: "Top 5 States (default)"
                          r"\(default\)|\b(top|bottom|highest|lowest|ranked)\b|\b\d+\s+(states?|districts?)\b",
                          re.IGNORECASE)
_STOP = set("""a an the of in on at to for by with from and or is are was were be been how many much
what which who whom whose where when why show me give list tell total number count sum all any per
each vs versus top most least highest lowest than more less between during over under this that
these those it its has have had do does did kitna kitne kitni mein me ka ki ke se aur hai hain bane
banaye gaye wala wale""".split())

GROUND_SCHEMA = {
    "type": "object",
    "properties": {
        "places": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "states": {"type": "array", "items": {"type": "string"}},
            "explanation": {"type": "string"}}, "required": ["text", "states"]}},
        "categories": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "column": {"type": "string"},
            "values": {"type": "array", "items": {"type": "string"}}}, "required": ["text", "column", "values"]}},
        "names": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "search": {"type": "string"}}, "required": ["text", "search"]}},
        "unclear": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}}}, "required": ["text", "question", "options"]}},
    },
    "required": ["places", "categories", "names", "unclear"],
}

REGION_SCHEMA = {
    "type": "object",
    "properties": {"variants": {"type": "array", "items": {"type": "object", "properties": {
        "label": {"type": "string"}, "states": {"type": "array", "items": {"type": "string"}}},
        "required": ["label", "states"]}}},
    "required": ["variants"],
}


def _geo():
    from app.semantic.geography import get_geography

    return get_geography()


def state_list() -> list[tuple[int, str]]:
    """(LGD code, name) for every state/UT present in the master table."""
    vals = P.values_of("state_district_master", "state_name") or {}
    out = set()
    for name in vals:
        r = _geo().resolve(name)
        if r.status == "resolved" and r.matches and r.matches[0].level == "state":
            out.add((r.matches[0].state_code, r.matches[0].name))
    return sorted(out, key=lambda x: x[1])


# --------------------------------------------------------------------------- #
# code glossary (from GOVERNANCE.md, so editing the doc updates it)
# --------------------------------------------------------------------------- #
_PAIR_RE = re.compile(r"`'([^'`]+)'`\s*(?:=\s*([A-Za-z][A-Za-z \-]*[A-Za-z])|\(([^)]+)\))")


@lru_cache
def _glossary_pairs() -> tuple[tuple[str, str, str], ...]:
    """(column, code, meaning) parsed from bullets like "`hpr_type`: `'d'` (Doctor)"."""
    out = []
    for bullet in re.split(r"\n- ", coded_values()):
        col = re.search(r"`([a-z_]+)`", bullet)
        if not col:
            continue
        for code, eq, par in _PAIR_RE.findall(bullet):
            meaning = (eq or par).strip()
            if meaning and not meaning.lower().startswith(("a small", "and ", "e.g")):
                out.append((col.group(1), code, meaning))
    return tuple(out)


def glossary_matches(phrase: str) -> list[P.ValueMatch]:
    """Code values whose documented meaning equals the phrase ('doctors' → hpr_type 'd')."""
    t = P.singular(P._norm(phrase))
    if not t:
        return []
    out = []
    for col, code, meaning in _glossary_pairs():
        if P.singular(P._norm(meaning)) != t:
            continue
        for table, info in P.get_profile().get("tables", {}).items():
            vals = (info.get("text", {}).get(col) or {}).get("values") or {}
            if code in vals:
                out.append(P.ValueMatch(table, col, code, vals[code], 1.0, f"code for {meaning}"))
    return out


# --------------------------------------------------------------------------- #
# 1. candidates
# --------------------------------------------------------------------------- #
def _measure_stems() -> set[str]:
    """'prescription' from prescription_count, 'payment' from payment_amount: measure columns."""
    out = set()
    for info in P.get_profile().get("tables", {}).values():
        for col in info.get("columns", {}):
            m = re.match(r"([a-z_]+?)_(count|amount|total|counts)$", col)
            if m:
                out.add(P.singular(m.group(1).replace("_", " ")))
    return out


def _is_measure_phrase(text: str) -> bool:
    """Only product/entity/measure words ("bridge", "Scan & Pay transactions", "prescriptions")?"""
    words = re.findall(r"[A-Za-z]+", text)
    stems = _measure_stems()
    return bool(words) and all(_MEASURE_RE.search(w) or w.lower() in _STOP or P.singular(w.lower()) in stems
                               for w in words)


def _in_user_text(phrase: str, user_text: str) -> bool:
    """Did the user actually write (something like) this phrase?"""
    words = {P.singular(w) for w in P._norm(user_text).split()}
    toks = [P.singular(w) for w in P._norm(phrase).split() if len(w) >= 3]
    return bool(toks) and any(t in words for t in toks)


def _related(phrase: str, value: str, cands: dict) -> bool:
    """Is a stored value evidenced for this phrase (text, code meaning or candidate)?"""
    import difflib

    a, b = P.singular(P._norm(phrase)), P.singular(P._norm(value))
    if not a or not b:
        return False
    if a == b or (len(b) >= 3 and (re.search(rf"\b{re.escape(b)}\b", a) or re.search(rf"\b{re.escape(a)}\b", b))):
        return True
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
        return True
    if any(P.singular(P._norm(m)) in a.split() or P.singular(P._norm(m)) == a
           for _, code, m in _glossary_pairs() if code == value):
        return True
    return any(P._norm(h.value) == P._norm(value) for k, hs in cands.items() if P._norm(k) == P._norm(phrase)
               for h in hs)


def _ngrams(text: str, n_max: int = 4) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9&'\-]*", text)
    out = []
    for n in range(n_max, 0, -1):
        for i in range(len(words) - n + 1):
            chunk = words[i:i + n]
            if chunk[0].lower() in _STOP or chunk[-1].lower() in _STOP:
                continue
            phrase = " ".join(chunk)
            if len(phrase) >= 3:
                out.append(phrase)
    return out


def candidates(text: str) -> dict[str, list[P.ValueMatch]]:
    """Phrases in the text that match real low-cardinality values or code meanings."""
    found: dict[str, list[P.ValueMatch]] = {}
    covered: list[str] = []
    for phrase in _ngrams(text):
        low = phrase.lower()
        if any(low in c for c in covered) or _is_measure_phrase(phrase):
            continue
        hits = glossary_matches(phrase) + [
            m for m in P.match_term(phrase, min_score=0.86)
            if not _ID_COL_RE.search(m.column) and m.column not in _GEO_TEXT_COLS
            and m.column not in _NAME_COLS and (m.how != "contains" or len(phrase) >= 5)]
        if hits:
            found[phrase] = hits[:8]
            covered.append(low)
    return found


# --------------------------------------------------------------------------- #
# 2. prompts
# --------------------------------------------------------------------------- #
def catalog_for_model(max_values: int = 25) -> str:
    """Real values of every categorical column (ids, names, geography left out)."""
    lines = []
    for key, info in P.get_profile().get("tables", {}).items():
        cols = []
        for col, meta in info.get("text", {}).items():
            if col in _GEO_TEXT_COLS or col in _NAME_COLS or _ID_COL_RE.search(col):
                continue
            vals = meta.get("values")
            if vals:
                shown = [v for v in list(vals)[:max_values] if v != "NULL"]
                more = f" …+{len(vals) - max_values}" if len(vals) > max_values else ""
                cols.append(f"  {key}.{col}: " + " | ".join(shown) + more)
        if cols:
            lines.append("\n".join(cols))
    return "\n".join(lines)


def ground_system() -> str:
    states = ", ".join(n for _, n in state_list())
    return f"""You link the words of a data question to the REAL values stored in an Indian health
database (ABDM). Copy values EXACTLY from the lists below — never invent one.

Find each word/phrase in the question that NARROWS the data to a subset, and put it in ONE list:
- "places": a state, district, or region/zone ("north east", "south india", "seven sisters",
  "hindi belt"). "states" = the member states, copied from STATE LIST. A region → ALL its members.
  A district → ["District, State"]. Skip places listed as ALREADY RESOLVED.
- "categories": ownership, facility type, professional type, payment status, solution type…
  "column" = "table.column" from REAL VALUES (pick the table that holds what is being counted);
  "values" = stored values — include EVERY stored spelling of the same meaning ('Pending' and
  'PENDING'; 'FAIL', 'FAILURE', 'FAILED'). Coded columns: see CODE MEANINGS.
- "names": a specific facility, hospital, bridge or partner → "search" = a short phrase ("AIIMS").
- "unclear": ONLY if a phrase has two genuinely different meanings that change the answer; give
  "question" and 2-4 "options" in plain words.
NOT filters (leave out): what is being counted (ABHA, Scan & Share, transactions, facilities,
links), time periods, ranking words ("top", "most"), and "by state"/"which state" (a breakdown,
not a place). A counted thing that IS a category is a filter: "how many doctors" → hpr_type 'd'.
Nothing narrows the data → all four lists empty.

STATE LIST: {states}

CODE MEANINGS:
{coded_values()}

REAL VALUES (table.column: stored values):
{catalog_for_model()}

Return JSON: {{"places": [], "categories": [], "names": [], "unclear": []}}"""


def _region_system() -> str:
    states = ", ".join(n for _, n in state_list())
    return f"""Which Indian states/UTs make up a place or region named by a user?
Copy names EXACTLY from STATE LIST. If people commonly define it in more than one way (e.g. with
or without a UT), return each common definition as a separate variant (max 3), most common first.
If it is not a real place/region of India, return no variants.

STATE LIST: {states}

Return JSON: {{"variants": [{{"label": "short description", "states": ["..."]}}]}}"""


# --------------------------------------------------------------------------- #
# 3. verify
# --------------------------------------------------------------------------- #
def _resolve_place(value: str) -> dict | None:
    """'Assam' / 'Patna, Bihar' / 'Odisa' → {level, code, name, state_code}."""
    name, _, st = value.partition(",")
    r = _geo().resolve(name.strip())
    if r.status in ("resolved", "ambiguous") and r.matches:
        ms = r.matches
        if st.strip():
            ms = [m for m in ms if (m.state_name or "").lower() == st.strip().lower()] or ms
        if r.status == "resolved" or len(ms) == 1:
            m = ms[0]
            return {"level": m.level, "code": m.lgd_code, "name": m.name, "state_code": m.state_code}
    hits = [h for h in P.match_term(name, ["state_district_master"], min_score=0.8) if h.column == "state_name"]
    if hits:
        r = _geo().resolve(hits[0].value)
        if r.status == "resolved" and r.matches:
            m = r.matches[0]
            return {"level": m.level, "code": m.lgd_code, "name": m.name, "state_code": m.state_code}
    return None


def _geo_filter(mention: str, places: list[dict], explanation: str = "") -> dict:
    level = "district" if any(p["level"] == "district" for p in places) else "state"
    codes = sorted({p["code"] for p in places})
    names = list(dict.fromkeys(p["name"] for p in places))
    col, alt = ("district_code", "district") if level == "district" else ("state_code", "state")
    label = names[0] if len(names) == 1 else f"{len(names)} {level}s: {', '.join(names)}"
    return {
        "mention": mention, "kind": "geography", "level": level, "codes": codes, "names": names,
        "sql": f"{col} IN ({', '.join(map(str, codes))})  -- named `{alt}` in linked_facility and scan_pay",
        "label": f"“{mention}” → {label}", "explanation": explanation,
    }


def _value_filter(mention: str, column: str, values: list[str]) -> dict | None:
    """Exact stored spellings of the values, in every table that has this column."""
    tables = P.get_profile().get("tables", {})
    table, _, col = column.partition(".")
    if not col:
        col, table = table, ""
    keys = {P._norm(v) for v in values}
    where: dict[str, list[str]] = {}
    for t, info in tables.items():
        vals = (info.get("text", {}).get(col) or {}).get("values") or {}
        hit = sorted(v for v in vals if P._norm(v) in keys)
        if hit:
            where[t] = hit
    if not where:
        return None
    t0 = table if table in where else next(iter(where))
    vals0 = (tables[t0].get("text", {}).get(col) or {}).get("values") or {}
    if len(where[t0]) > 1 and sum(vals0[v] for v in where[t0]) >= 0.97 * max(1, sum(vals0.values())):
        return {"noop": True}  # keeps ~every row: not a real filter
    exact = where.get(table) or next(iter(where.values()))
    quoted = ", ".join("'" + v.replace("'", "\\'") + "'" for v in exact)
    op = f"= {quoted}" if len(exact) == 1 else f"IN ({quoted})"
    return {"mention": mention, "kind": "value", "table": table if table in where else next(iter(where)),
            "column": col, "values": exact, "tables": sorted(where),
            "alts": [{"column": col, "values": exact, "tables": sorted(where)}],
            "sql": f"{col} {op}  -- column exists in: {', '.join(sorted(where))}",
            "label": f"“{mention}” → {col} {op}"}


def _name_filter(mention: str, phrase: str) -> dict | None:
    safe = re.sub(r"[^\w\s\-&.]", "", phrase).strip().upper()
    if len(safe) < 3:
        return None
    found: list[str] = []
    where: list[str] = []
    for table, info in P.get_profile().get("tables", {}).items():
        for col in info.get("text", {}):
            if col in _NAME_COLS:
                hits = [v for v, _ in P.search_values(table, col, safe, limit=3)]
                if hits:
                    where.append(f"{table}.{col}")
                    found += hits
    if not found:
        return None
    return {"mention": mention, "kind": "name", "values": [safe], "matches": found[:3], "columns": where,
            "sql": f"UPPER(<name column>) LIKE '%{safe}%'  -- use the name column of the table you query "
                   f"(found in: {', '.join(where)}); no join is needed for it",
            "label": f"“{mention}” → names containing '{safe}' (e.g. {', '.join(found[:2])})"}


def _closest(mention: str, limit: int = 4) -> list[str]:
    hits = glossary_matches(mention) + [h for h in P.match_term(mention, min_score=0.6)
                                        if not _ID_COL_RE.search(h.column)]
    # Suggestions may be looser than filters: stored values containing one of the words.
    for w in P._norm(mention).split():
        if len(w) >= 5:
            hits += [h for h in P.match_term(w, min_score=0.8) if not _ID_COL_RE.search(h.column)
                     and h.column not in _NAME_COLS and h.column not in _GEO_TEXT_COLS]
            hits += [P.ValueMatch(t, c, v, n, 0.5, "word")
                     for t, info in P.get_profile().get("tables", {}).items()
                     for c, meta in info.get("text", {}).items()
                     if c not in _NAME_COLS and c not in _GEO_TEXT_COLS and not _ID_COL_RE.search(c)
                     for v, n in (meta.get("values") or {}).items()
                     if re.search(rf"\b{re.escape(P.singular(w))}", P._norm(v))]
    seen, out = set(), []
    for h in hits:
        if h.value.lower() not in seen:
            seen.add(h.value.lower())
            out.append(h.value)
    return out[:limit]


# Words naming a LEVEL or KIND of thing ("districts", "state-wise", "facilities"),
# never a value to filter on: they say how to group or what to count.
_LEVEL_WORDS = {"state", "states", "district", "districts", "region", "regions", "india", "country", "nation",
                "national", "level", "levels", "wise", "area", "areas", "city", "cities", "block", "blocks",
                "village", "villages", "facility", "facilities", "hospital", "hospitals", "place", "places",
                "location", "locations", "zone", "zones", "ut", "uts", "union", "territory", "territories"}


def _is_level_phrase(text: str) -> bool:
    words = [w for w in re.split(r"[\s\-_/]+", P._norm(text)) if w]
    return bool(words) and all(w in _LEVEL_WORDS for w in words)


def _ask_unverified(text: str, ambiguities: list, notes: list) -> None:
    if _is_level_phrase(text):
        return  # "districts" = group by district, not a value that is missing
    close = _closest(text)
    if close:
        ambiguities.append({"question": f"I couldn't find “{text}” exactly in the data. Did you mean one of these?",
                            "options": close + ["Ignore it"], "dimension": "grounding", "mention": text})
    elif not _is_measure_phrase(text) and not _MEASURE_RE.search(text):
        notes.append(f"“{text}” does not appear in the data, so it was not used as a filter.")


def expand_region(place: str, llm) -> list[dict]:
    """Member states of a named region → [{label, places}]. A region defined in
    GOVERNANCE.md §11 ("Standard regions") is used as written; others come from a
    focused model call (and are shown on the confirm card)."""
    std = governance.regions().get(governance._region_key(place))
    if std:
        places = [p for p in (_resolve_place(s) for s in std["states"]) if p]
        if places:
            return [{"label": std["name"], "places": places}]
    try:
        out = llm.generate_json(_region_system(), f"PLACE: {place}", schema=REGION_SCHEMA, schema_name="region")
    except Exception:  # noqa: BLE001
        logger.warning("region expansion failed", exc_info=True)
        return []
    variants = []
    for v in (out.get("variants") if isinstance(out, dict) else None) or []:
        places = [p for p in (_resolve_place(str(s)) for s in (v.get("states") or [])) if p]
        if places:
            variants.append({"label": str(v.get("label") or place), "places": places})
    return variants[:3]


def _phrase_for(text: str, values: list[str], cands: dict[str, list[P.ValueMatch]], question: str) -> str:
    """Small models sometimes label a mention with the column name; recover the
    user's own phrase from the candidates that point at the chosen value."""
    qwords = set(P._norm(question).split())
    cols = {c for info in P.get_profile().get("tables", {}).values() for c in info.get("text", {})}
    is_identifier = bool(re.fullmatch(r"[a-z_]+\.[a-z_]+", text)) or text in cols
    if not question or (not is_identifier and set(P._norm(text).split()) & qwords):
        return text
    keys = {P._norm(v) for v in values}
    for phrase, hits in cands.items():
        if any(P._norm(h.value) in keys for h in hits):
            return phrase
    return text


def verify(out: dict, resolved_codes: set[int], n_states: int,
           cands: dict[str, list[P.ValueMatch]] | None = None,
           question: str = "") -> tuple[list[dict], list[dict], list[str]]:
    """Check the model's mapping against the data. Returns (filters, ambiguities, notes)."""
    cands = cands or {}
    filters, ambiguities, notes = [], [], []
    for p in out.get("places") or []:
        text = str(p.get("text") or "").strip()
        places = [x for x in (_resolve_place(str(s)) for s in (p.get("states") or [])) if x]
        codes = {x["code"] for x in places}
        if not text or (places and codes <= resolved_codes):
            continue
        if places and n_states and len(codes) >= 0.8 * n_states:
            continue  # "all states" is a breakdown, not a filter
        if places:
            filters.append(_geo_filter(text, places, str(p.get("explanation") or "")))
        else:
            _ask_unverified(text, ambiguities, notes)
    for c in out.get("categories") or []:
        values = [str(v).strip() for v in (c.get("values") or []) if str(v).strip()]
        c = dict(c, column=_repair_column(str(c.get("text") or ""), str(c.get("column") or ""), values))
        text = _phrase_for(str(c.get("text") or "").strip(), values, cands, question)
        if not text or _is_measure_phrase(text):
            continue
        if question and not _in_user_text(text, question):
            continue  # the model's own idea, not the user's words
        col_name = str(c.get("column") or "").partition(".")[2] or str(c.get("column") or "")
        stored = {P._norm(v) for info in P.get_profile().get("tables", {}).values()
                  for v in ((info.get("text", {}).get(col_name) or {}).get("values") or {})}
        real = [v for v in values if P._norm(v) in stored]
        if real and not any(_related(text, v, cands) for v in real) and not [
                m for m in P.match_term(text) if m.how == "exact"]:
            continue  # a real value with no evidence for this phrase (e.g. "AIIMS" → 'Government')
        # Evidence beats a guess: if the phrase IS a stored value (exact match)
        # but the model chose something else, use the exact match.
        exact = [m for m in P.match_term(text) if m.how == "exact" and not _ID_COL_RE.search(m.column)
                 and m.column not in _GEO_TEXT_COLS and m.column not in _NAME_COLS]
        chosen = {(str(c.get("column") or "").partition(".")[2] or str(c.get("column") or ""), P._norm(v))
                  for v in values}
        if exact and not any((m.column, P._norm(m.value)) in chosen for m in exact):
            c = {"column": f"{exact[0].table}.{exact[0].column}"}
            values = [exact[0].value]
        col = str(c.get("column") or "").partition(".")[2] or str(c.get("column") or "")
        f = (_name_filter(text, text) if col in _NAME_COLS else
             _value_filter(text, str(c.get("column") or ""), values) if values else None)
        if f and f.get("noop"):
            continue
        if f:
            filters.append(f)
            # Same phrase is an exact stored value in other columns too ("active" =
            # linked_facility.active 't' AND bridge_integrator.status 'ACTIVE'):
            # carry those as per-table alternatives; the queried table picks one.
            for h in cands.get(text, []) + [m for m in P.match_term(text) if m.how == "exact"]:
                if (h.how == "exact" or h.how.startswith("code for")) and h.column != f.get("column") \
                        and h.column not in _GEO_TEXT_COLS and h.column not in _NAME_COLS:
                    alt = _value_filter(text, f"{h.table}.{h.column}", [h.value])
                    if alt and not alt.get("noop"):
                        filters.append(alt)
        else:
            _ask_unverified(text, ambiguities, notes)
    for n in out.get("names") or []:
        text = str(n.get("text") or "").strip()
        if question and text and not _in_user_text(text, question):
            continue
        f = _name_filter(text, str(n.get("search") or text)) if text else None
        if f:
            filters.append(f)
        elif text:
            _ask_unverified(text, ambiguities, notes)
    for u in out.get("unclear") or []:
        opts = [str(o).strip() for o in (u.get("options") or []) if str(o).strip()][:4]
        if str(u.get("text") or "").strip() and len(opts) >= 2:
            ambiguities.append({"question": str(u.get("question") or f"What do you mean by “{u['text']}”?"),
                                "options": opts, "dimension": "grounding"})
    # Never ask about a phrase another entry already grounded (small models emit
    # a broken duplicate of a correct mapping).
    done = {P._norm(f["mention"]) for f in filters}
    ambiguities = [a for a in ambiguities if P._norm(a.get("mention") or "") not in done or not a.get("mention")]
    notes = [n for n in notes if not any(f"“{f['mention']}”" in n for f in filters)]
    return filters, ambiguities, notes


def _real_columns() -> set[str]:
    return {c for info in P.get_profile().get("tables", {}).values() for c in info.get("text", {})}


def _repair_column(text: str, column: str, values: list[str]) -> str:
    """Small models swap fields ("text": "t.col", "column": "d"). Return a real
    column: the given one, the identifier found in `text`, or the column whose
    stored values contain the chosen values."""
    cols = _real_columns()
    if (column.partition(".")[2] or column) in cols:
        return column
    if (text.partition(".")[2] or text) in cols:
        return text
    keys = {P._norm(v) for v in values}
    for t, info in P.get_profile().get("tables", {}).items():
        for col, meta in info.get("text", {}).items():
            if keys and keys <= {P._norm(v) for v in (meta.get("values") or {})}:
                return f"{t}.{col}"
    return column


def _place_complete(place_text: str, filters: list[dict], resolved_geo: list, ambiguities: list,
                    llm, n_states: int, districts: list[str] | None = None) -> None:
    """Completeness: a place the user named must end up resolved, grounded or asked about.
    `districts`: district readings of the same words ("North East, Delhi")."""
    if not place_text or _NO_PLACE_RE.search(place_text) or resolved_geo:
        return
    if any(f["kind"] == "geography" for f in filters) or any(a["dimension"] == "grounding" for a in ambiguities):
        return
    words = set(P._norm(place_text).split())
    if any(words & set(P._norm(f["mention"]).split()) for f in filters):
        return  # the phrase is a name/category already grounded ("AIIMS facilities"), not a place
    variants = [v for v in expand_region(place_text, llm)
                if not (n_states and len({p["code"] for p in v["places"]}) >= 0.8 * n_states)]
    if districts and variants:
        # Both readings exist in the data: the user must choose.
        ambiguities.append({
            "question": f"By “{place_text}”, do you mean a region or the district?",
            "options": [f"{v['label']}: {', '.join(p['name'] for p in v['places'])}" for v in variants]
                       + [f"{d} district" for d in districts],
            "dimension": "grounding",
        })
        return
    if districts:
        places = [p for p in (_resolve_place(d) for d in districts) if p]
        if places:
            filters.append(_geo_filter(place_text, places, "district"))
            return
    if len(variants) == 1:
        filters.append(_geo_filter(place_text, variants[0]["places"], variants[0]["label"]))
    elif variants:
        ambiguities.append({
            "question": f"Which states should “{place_text}” include?",
            "options": [f"{v['label']}: {', '.join(p['name'] for p in v['places'])}" for v in variants],
            "dimension": "grounding",
        })
    else:
        ambiguities.append({"question": f"I couldn't match “{place_text}” to states or districts in the data. "
                                        "Which states or districts do you mean?",
                            "options": [], "dimension": "grounding"})


def ground(question: str, clar_text: str, resolved: dict, llm, interpretation: dict | None = None) -> dict:
    """candidates → map → verify → completeness. Returns {filters, ambiguities, notes, candidates}."""
    if not P.get_profile().get("tables"):
        return {"filters": [], "ambiguities": [], "notes": [], "candidates": {}}
    interpretation = interpretation or {}
    text = question + ("\n" + clar_text if clar_text else "")
    cands = candidates(text)
    resolved_geo = resolved.get("geography") or []
    resolved_codes = {c for g in resolved_geo for c in (g.get("lgd_code"), g.get("state_code")
                                                         if g.get("level") == "state" else None) if c is not None}
    parts = [f"QUESTION:\n{question}"]
    if clar_text:
        parts.append(f"USER'S CLARIFICATION ANSWERS (authoritative):\n{clar_text}")
    hint = {k: interpretation.get(k) for k in ("metric", "geography", "filters") if interpretation.get(k)}
    if hint:
        parts.append("WHAT AN EARLIER STEP UNDERSTOOD (hint): " + "; ".join(f"{k}: {v}" for k, v in hint.items()))
    if resolved_geo:
        parts.append("ALREADY RESOLVED PLACES (skip): " + ", ".join(
            f"{g.get('name')} ({g.get('level')})" for g in resolved_geo))
    uncertain = resolved.get("uncertain_geography") or []
    if uncertain:
        parts.append("PLACE WORDS THAT MATCH A DISTRICT NAME BUT MAY MEAN A REGION (decide from the wording; "
                     "if both are plausible put it in \"unclear\" with both options):\n" + "\n".join(
                         f"- “{u['text']}” = district {', '.join(u['candidates'])} — or a region?" for u in uncertain))
    if cands:
        parts.append("PHRASES THAT MATCH STORED VALUES (strong hints):\n" + "\n".join(
            f"- “{k}” → " + "; ".join(f"{m.table}.{m.column} = '{m.value}'" for m in v) for k, v in cands.items()))
    try:
        out = llm.generate_json(ground_system(), "\n\n".join(parts), schema=GROUND_SCHEMA, schema_name="grounding")
        out = out if isinstance(out, dict) else {}
    except Exception:  # noqa: BLE001 - grounding is an aid; never fatal
        logger.warning("grounding LLM call failed", exc_info=True)
        out = {}
    # Deterministic evidence the model dropped is added back: glossary codes and
    # exact / word-form stored values ("pending" = 'PENDING') are as strong as it gets.
    mapped = {str(c.get("text") or "").lower() for c in out.get("categories") or []}
    for phrase, hits in cands.items():
        strong = ([h for h in hits if h.how.startswith("code for")]
                  or [h for h in hits if h.how in ("exact", "word form")])
        if strong and phrase.lower() not in mapped:
            out.setdefault("categories", []).append(
                {"text": phrase, "column": f"{strong[0].table}.{strong[0].column}", "values": [strong[0].value]})
    n_states = len(state_list())
    filters, ambiguities, notes = verify(out, resolved_codes, n_states, cands, text)
    if uncertain:  # "north east": region or the Delhi district? Decided here, not by the model.
        u_text = uncertain[0]["text"]
        wording = _region_or_district(question, u_text)
        if wording != "region":
            # Unless the user's words settle it, a place the model mapped to the
            # region still gets the question (the district reading exists in the data).
            # A facility-name match on the same word ("names containing SOUTH")
            # must not stand in for the place decision either.
            words = set(P._norm(u_text).split())
            filters = [f for f in filters
                       if not (f["kind"] in ("geography", "name") and words & set(P._norm(f["mention"]).split()))]
            if wording == "district":
                places = [x for x in (_resolve_place(c) for u in uncertain for c in u["candidates"]) if x]
                if places:
                    filters.append(_geo_filter(u_text, places, "district"))
            else:
                _place_complete(u_text, filters, resolved_geo, ambiguities, llm, n_states,
                                [c for u in uncertain for c in u["candidates"]])
    if interpretation.get("geography"):
        _place_complete(str(interpretation["geography"]), filters, resolved_geo, ambiguities, llm, n_states)
    _modifiers_covered(question, clar_text, filters, resolved, ambiguities, notes)
    filters = _merge(filters)
    return {"filters": filters, "ambiguities": ambiguities, "notes": notes,
            "candidates": {k: [f"{m.table}.{m.column}={m.value}" for m in v] for k, v in cands.items()}}


_COUNT_SPAN_RE = re.compile(r"\b(?:how many|number of|count of|total)\s+(.+?)(?=\s+(?:are|were|is|was|have|has|"
                            r"in|on|at|from|during|by|for|with|registered|created|made|linked|there)\b|[?.,]|$)", re.I)
_MODIFIER_STOP = {"the", "a", "an", "of", "and", "or", "all", "new", "total", "unique", "distinct", "different",
                  "registered", "created", "existing", "overall", "separate", "individual"}


def count_modifiers(question: str) -> list[str]:
    """Words that restrict what a count counts: "how many Ayush wellness spa
    facilities" → ["ayush wellness spa"]. The last word is the counted noun
    unless it is a known measure word; measure words never restrict."""
    m = _COUNT_SPAN_RE.search(question)
    if not m:
        return []
    words = [w for w in P._norm(m.group(1)).split() if w.isalpha()]
    if words and not _MEASURE_RE.search(words[-1]):
        words = words[:-1]  # "doctors", "pharmacies": the counted entity itself
    out, cur = [], []
    for w in words:
        if w in _MODIFIER_STOP or _MEASURE_RE.search(w) or len(w) < 3:
            if cur:
                out.append(" ".join(cur))
            cur = []
        else:
            cur.append(w)
    if cur:
        out.append(" ".join(cur))
    return out


def _modifiers_covered(question: str, clar_text: str, filters: list[dict], resolved: dict,
                       ambiguities: list, notes: list) -> None:
    """Never silently ignore a restriction: every modifier of the counted thing
    must be matched to the data, be a resolved place, or be asked/noted."""
    covered = set()
    for f in filters:
        covered |= {P.singular(w) for w in P._norm(f["mention"]).split()}
    for g in (resolved.get("geography") or []) + (resolved.get("uncertain_geography") or []):
        covered |= set(P._norm(str(g.get("name") or g.get("text") or "")).split())
    for a in ambiguities:
        covered |= set(P._norm(a.get("mention") or a.get("question") or "").split())
    clar = P._norm(clar_text)
    for mod in count_modifiers(question):
        words = {P.singular(w) for w in mod.split()}
        if words & covered or P._norm(mod) in clar:
            continue
        # The word IS a stored value in another form ("successful" = 'SUCCESS'): ground it.
        strong = [m for m in P.match_term(mod) if m.how in ("exact", "word form")
                  and not _ID_COL_RE.search(m.column) and m.column not in _NAME_COLS
                  and m.column not in _GEO_TEXT_COLS]
        if strong and len({P._norm(m.value) for m in strong}) == 1:
            new = [f for f in (_value_filter(mod, f"{m.table}.{m.column}", [m.value]) for m in strong)
                   if f and not f.get("noop")]
            if new:
                filters.extend(new)
                continue
        _ask_unverified(mod, ambiguities, notes)


_REGION_WORD_RE = re.compile(r"\b(states?|india|indian|region|regional|rajya|rajyon|pradesh)\b|राज्य|भारत", re.I)
_DISTRICT_WORD_RE = re.compile(r"\b(district|districts|zila|jila|delhi)\b|जिला|ज़िला|दिल्ली", re.I)


def _region_or_district(question: str, place: str) -> str | None:
    """Does the user's wording settle a region/district name? Looks at the words
    right after the place ("north east states", "north east district")."""
    m = re.search(re.escape(place.lower()) + r"\W*((?:\w+\W*){0,2})", question.lower())
    after = m.group(1) if m else ""
    if _DISTRICT_WORD_RE.search(after) or re.search(r"\bdelhi\b|दिल्ली", question, re.I):
        return "district"
    if _REGION_WORD_RE.search(after):
        return "region"
    return None


def _merge(filters: list[dict]) -> list[dict]:
    """Drop duplicates; one phrase mapped to different columns (coded 'G' in most
    tables, 'Government' in scan_share) becomes ONE filter with per-table variants."""
    out: list[dict] = []
    seen: set[str] = set()
    for f in filters:
        if f["sql"] in seen:
            continue
        seen.add(f["sql"])
        prev = next((o for o in out if o["kind"] == "value" == f["kind"]
                     and P._norm(o["mention"]) == P._norm(f["mention"])), None)
        if prev is None:
            out.append(f)
            continue
        prev.setdefault("variants", [prev["sql"]]).append(f["sql"])
        prev["alts"] = prev.get("alts", []) + f.get("alts", [])
        prev["sql"] = ("apply exactly ONE of these — the one on the table that holds what is counted: "
                       + " | ".join(prev["variants"]))
        prev["label"] += " (or " + f["label"].split("→", 1)[1].strip() + ")"
    return out


def complete_places(grounding: dict, interpretation: dict, resolved: dict, llm) -> dict:
    """After the understand step: a place in its interpretation that is neither
    resolved nor grounded gets a focused region call or a question."""
    filters = list(grounding.get("filters") or [])
    ambiguities = list(grounding.get("ambiguities") or [])
    place = str((interpretation or {}).get("geography") or "")
    if place and P.get_profile().get("tables"):
        _place_complete(place, filters, resolved.get("geography") or [], ambiguities, llm, len(state_list()))
    return dict(grounding, filters=_merge(filters), ambiguities=ambiguities)


_ENTITY_OF = (("hip", "facilities"), ("hfr", "facilities"), ("hosp", "facilities"), ("fac", "facilities"),
              ("hpr", "professionals"), ("bridge", "bridges"))
_COUNT_RE = re.compile(r"\bhow many\b|\bnumber of\b|\bcount\b|\btotal\b|kitne|kitni|कितने|कितनी|संख्या", re.I)
_GRAIN_SAID_RE = re.compile(r"\bdistinct\b|\bunique\b|\bdifferent\b|\brows?\b|\beach link\b|\bevery link\b", re.I)


def grain_question(table: str, text: str) -> dict | None:
    """A count over a table with no measure column whose rows repeat an entity
    (linked_facility: 187k link rows, 144k facilities) can mean rows or distinct
    entities. Ask, unless the user already said which. Derived from the profile."""
    info = P.get_profile().get("tables", {}).get(table)
    if not info or not _COUNT_RE.search(text) or _GRAIN_SAID_RE.search(text):
        return None
    if any(re.search(r"(_(count|amount|total)|^counts)$", c) for c in info.get("columns", {})):
        return None  # has a measure column: counts come from it
    rows = info.get("rows") or 0
    for col, meta in info.get("text", {}).items():
        d = meta.get("distinct") or 0
        if not re.search(r"(^|_)id$", col) or not rows or not 0.05 * rows <= d <= 0.95 * rows:
            continue
        entity = next((e for p, e in _ENTITY_OF if col.startswith(p)), None)
        if not entity or re.search(rf"\b{entity}\b(?!-)", text, re.I):
            continue  # unknown entity, or the user asked for that entity by name
        # The user's own counted word ("links"), else "row".
        m = re.search(r"\bhow many\s+(?:[\w-]+\s+){0,3}?([a-z]+s)\b", text, re.I)
        noun = P.singular(m.group(1).lower()) if m and not m.group(1).lower().endswith("ss") else "row"
        one = P.singular(entity)
        return {"question": f"Should I count every {noun}, or each {one} once? "
                            f"(The data has {rows:,} {noun}s but {d:,} distinct {entity}.)",
                "options": [f"Every {noun} (each row counted)", f"Each {one} once (distinct {entity})"],
                "dimension": "metric"}
    return None


# Model questions that the question or the data already settle.
_SHOW_HOW_MANY_RE = re.compile(
    r"\btop \d+\b.*\b(all|every|full|complete|entire)\b|\b(all|every|full|complete)\b.*\btop \d+\b|"
    r"how many (rows|results|items|entries|records) (to|should|do you want)|\bfull list\b|\bcomplete list\b", re.I)
_SHOW_OPTION_RE = re.compile(r"^\s*(top \d+|all\b|every\b|full|complete|\d+\b|only the top)", re.I)
_GRAIN_Q_RE = re.compile(r"\bunique\b|\bdistinct\b|\bindividual|\bonce\b|\b(records?|registrations?|rows?)\b.*\bor\b",
                         re.I)


# Words that name something measurable in this data (any one is enough).
MEASURABLE_RE = re.compile(
    r"abha|health ?id|scan|pay|transaction|record|link|prescription|facilit|hospital|clinic|pharmac|"
    r"professional|doctor|nurse|hpr|hfr|bridge|integrator|vendor|registr|regist|amount|payment|population|"
    r"आभा|अभा|स्कैन|रिकॉर्ड|अस्पताल|डॉक्टर", re.I)
_TOTAL_OPT_RE = re.compile(r"\btotal\b|\bsingle\b|\boverall\b|\baggregate|\bcombined\b|\bone number\b", re.I)
_SPLIT_OPT_RE = re.compile(r"\bby\b|broken down|break ?down|\bper\b|\beach\b|-?wise\b|\bsplit\b", re.I)
_COUNT_OPT_RE = re.compile(r"\bnumber\b|\bcount\b|\bhow many\b", re.I)
_AMOUNT_OPT_RE = re.compile(r"\bamount\b|\bvalue\b|\bsum\b|\brupees?\b|₹", re.I)
_OPTIONAL_FILTER_RE = re.compile(r"\bfilter\b|\brestrict|\bnarrow|\blimit (it )?to\b|\bonly\b", re.I)
_ALL_RE = re.compile(r"\ball\b|\bevery\b|\boverall\b|\baggregate\b|\bno filter\b|\bany\b", re.I)


def _stems(phrase: str) -> list[str]:
    out = []
    for w in P._norm(phrase).split():
        w = P.singular(w)
        if len(w) >= 4:
            out.append(w[:max(4, len(w) - 2)])
    return out


_QUALIFIER_Q_RE = re.compile(r"\b(high|higher|highest|low|lower|lowest|top|bottom|best|worst|good|poor|rate|"
                             r"percent\w*|share|proportion|ratio|average|threshold|compared?|relative|per)\b|%",
                             re.IGNORECASE)

_BASE_GIVEN_RE = re.compile(r"(%|\bpercent(age)?|\bshare|\bproportion|\bfraction|\bpart)\s+of\s+"
                            r"(the\s+)?(total|all|overall|\w+['’]s|\w+\s+(abha|scan|records?|facilit\w*|transactions?))",
                            re.IGNORECASE)

_METRIC_WORD_RE = re.compile(r"\b(metric|measure|source|which count|what count|which number)\b", re.I)
_VAGUE_OPTION_RE = re.compile(r"^\s*(an?other|other|some other|something else|a different|different|none of)"
                              r"\b", re.I)
# Words that add nothing to "which product" ("the count from ABHA ID creation data").
_OPTION_FILLER = frozenset("""a an the of from in for use using count counts number numbers total totals data
table source id ids created creation creations made generated registered transactions value values sum
i e as is""".split())
_PRODUCTS = {
    "abha": r"\babha|health id", "scan_share": r"scan\s*(&|and)?\s*share", "scan_pay": r"scan\s*(&|and)?\s*pay|payment",
    "records": r"record|link|prescription|report", "facilities": r"facilit|hospital|hfr",
    "professionals": r"professional|doctor|nurse|pharmacist|hpr", "bridges": r"bridge|integrator|software",
}


def settled(amb: dict, text: str, grounding: dict | None, grain_from_data: bool) -> str | None:
    """Why a question the MODEL wants to ask is already settled (→ drop it), or None.
    Applied only to model-written questions; data-derived ones (duplicate place
    names, grain, values not found) are always kept.
      1. how many rows to show — the default is top 10 ("the most" = one).
      2. rows vs unique — the data decides whether that reading exists (grain_question).
      3. the meaning of a phrase grounding already matched to an exact stored value,
         when the user also said what is counted;
      4. an offer to add a filter the user never mentioned ("all, or only government?");
      5. a measure question on "how many <thing the data names>" (and "number or amount?");
      6. "broken down, or a single total?" on "how many" with no breakdown asked;
      7. a "which measure?" whose options offer at most one product (7b: whatever the
         label, when the options are only the named product and a vague alternative);
      8. a generic "which metric?" when the question ranks BY a named product;
      9. "a share of which total?" when the question states it."""
    q = f"{amb.get('question', '')} " + " ".join(amb.get("options") or [])
    opts = amb.get("options") or []
    # 8. a generic "which metric / measure?" when the question already names a product
    #    ("Top 5 states by Scan & Share transactions" → "What metric for 'Top'?").
    #    The product must be what the ranking is measured BY ("by / most / highest
    #    Scan & Share"); in "top facilities" the facilities are what is ranked.
    if (re.search(r"\b(which|what)\b[^?]{0,30}\b(metric|measure)\b", amb.get("question", ""), re.I)
            and sum(bool(re.search(rf"\b(by|in terms of|most|highest|lowest|least|fewest|maximum|minimum)\b"
                                   rf".{{0,25}}({pat})", text, re.I)) for pat in _PRODUCTS.values()) == 1):
        return "the question names its measure"
    # 9. "a share / percent of WHICH total?" when the question states it ("1% of Bihar's
    #    ABHA IDs", "share of total ABHA IDs", "percent of all transactions").
    if (amb.get("about") == "base" or re.search(r"\b(total|base|denominator|percentage|share)\b",
                                                  amb.get("question", ""), re.I)) and _BASE_GIVEN_RE.search(text):
        return "the question states what the share is of"
    # 7. a "which measure?" question that offers only ONE product is not a choice
    #    ("Which metric for 'ABHA IDs'? — the ABHA count / something else").
    if amb.get("dimension") in ("metric", "measure") and MEASURABLE_RE.search(text):
        offered = {name for name, pat in _PRODUCTS.items() if any(re.search(pat, o, re.I) for o in opts)}
        if len(offered) <= 1:
            return "the question names its measure and the options offer no other product"
    # 7b. the same, whatever the model labelled the doubt: a question about which
    #     metric / measure / source to use, whose options are only the product the
    #     question already names and a vague alternative ("another source").
    #     Any option with real content (a threshold, a comparison) keeps the question.
    if opts and _METRIC_WORD_RE.search(amb.get("question", "")):
        named = {name for name, pat in _PRODUCTS.items() if re.search(pat, text, re.I)}
        kinds = []
        for o in opts:
            prods = {name for name, pat in _PRODUCTS.items() if re.search(pat, o, re.I)}
            rest = o
            for pat in _PRODUCTS.values():
                rest = re.sub(pat, " ", rest, flags=re.I)
            rest_words = [w for w in re.findall(r"[a-z0-9]+", rest.lower()) if w not in _OPTION_FILLER]
            kinds.append("vague" if (not prods and _VAGUE_OPTION_RE.search(o)) else
                         "named" if (prods and prods <= named and not rest_words) else "other")
        if named and "named" in kinds and set(kinds) <= {"named", "vague"}:
            return "the question names its measure; the options offer only that or a vague alternative"
    if _SHOW_HOW_MANY_RE.search(q) or (len(opts) >= 2 and all(_SHOW_OPTION_RE.search(o) for o in opts)):
        return "how many rows to show has a default"
    if _COUNT_RE.search(text) and _COUNT_OPT_RE.search(q) and _AMOUNT_OPT_RE.search(q):
        return "“how many” already asks for a count"
    from app.graph.sql_verify import _BREAKDOWN_Q_RE, _COUNT_Q_RE
    if (_COUNT_Q_RE.search(text) and not _BREAKDOWN_Q_RE.search(text) and _TOTAL_OPT_RE.search(q)
            and _SPLIT_OPT_RE.search(q)):
        return "“how many” with no breakdown asked is one total"
    if amb.get("dimension") == "metric" and _COUNT_RE.search(text) and MEASURABLE_RE.search(text):
        return "the user asked to count a thing the data names: the measure is settled"
    if _OPTIONAL_FILTER_RE.search(q) and _ALL_RE.search(q) and amb.get("dimension") != "metric":
        return "a filter the user didn't ask for has a default: none"
    if _GRAIN_Q_RE.search(q):
        return ("replaced by the data's own rows-vs-entities question" if grain_from_data
                else "the data has one row per counted entity")
    # 3 applies to "what does <phrase> mean?" only — not to a question about a QUALIFIER,
    # a base or a ranking that merely mentions the phrase ("high failures: count or rate?").
    about_meaning = (amb.get("about") not in ("qualifier", "base", "ranking", "breakdown", "period")
                     and not _QUALIFIER_Q_RE.search(q))
    if about_meaning and (_COUNT_RE.search(text) or _MEASURE_RE.search(text)):
        ql = q.lower()
        for f in (grounding or {}).get("filters") or []:
            if f.get("kind") in ("value", "name") and any(st in ql for st in _stems(f["mention"])):
                return f"“{f['mention']}” is already matched to the data ({f['label']})"
    return None


def interpretation_conflict(metric: str, grounding: dict | None, table_words: dict[str, tuple],
                            blurbs: dict[str, str] | None = None) -> str | None:
    """The interpretation must fit the data: if its metric counts a table that
    cannot hold a grounded value ("pharmacists" when 'Pharmacy' is stored only
    in facility tables), return the data fact for a second understanding."""
    m = metric.lower()
    implied = {t for t, words in table_words.items() if any(w in m for w in words)}
    if not implied:
        return None
    prof = P.get_profile().get("tables", {})
    for f in (grounding or {}).get("filters") or []:
        if f.get("kind") != "value":
            continue
        places = [(t, a["column"], v) for a in f.get("alts") or [] for t in a.get("tables", []) for v in a["values"]]
        if not places or {t for t, _, _ in places} & implied:
            continue
        # The table that stores the value most often is what the word names.
        t, col, val = max(places, key=lambda x: ((prof.get(x[0], {}).get("text", {}).get(x[1]) or {})
                                                 .get("values", {}).get(x[2], 0)))
        about = f" — {blurbs[t]}" if blurbs and t in blurbs else ""
        return (f"DATA CHECK (from the database, overrides your reading): the user's word “{f['mention']}” is "
                f"the value {col} = '{val}' in table {t}{about}. So the question counts rows of {t} where "
                f"{col} = '{val}'. {', '.join(sorted(implied))} holds no such value — do NOT measure it. "
                f"Rewrite the interpretation accordingly.")
    return None


def understand_block(grounding: dict | None) -> str:
    """Verified matches for the understand step (build the interpretation on them)."""
    g = grounding or {}
    lines = [f"- {f['label']}" + (f"  (tables: {', '.join(f['tables'])})" if f.get("tables") else "")
             for f in g.get("filters") or []]
    lines += [f"- NOT IN DATA: {n}" for n in g.get("notes") or []]
    if not lines:
        return ""
    return ("WORDS ALREADY MATCHED TO THE REAL DATA (verified — build your interpretation on these; they "
            "say what the user's words mean in this database):\n" + "\n".join(lines))


def filters_block(grounding: dict | None) -> str:
    """Prompt block for the plan/SQL steps."""
    fs = (grounding or {}).get("filters") or []
    if not fs:
        return ""
    lines = ["GROUNDED FILTERS (verified against the real data — apply each one exactly, on the table you "
             "query; never filter on the user's raw words or on values not listed here):"]
    lines += [f"- {f['mention']}: {f['sql']}" for f in fs]
    return "\n".join(lines)

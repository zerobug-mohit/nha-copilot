"""Per-step system prompts and JSON schemas for the LangGraph pipeline.

Each step gets a short, single-purpose instruction plus only the governance
slices it needs (see governance.py). Schemas are passed to the LLM client, which
uses them for structured outputs where the server supports it (LM Studio, vLLM)
and otherwise just asks for JSON.
"""
from __future__ import annotations

from app.graph import governance

# --------------------------------------------------------------------------- #
# 1. Understand + clarify
# --------------------------------------------------------------------------- #
UNDERSTAND_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["data", "chat", "out_of_scope"]},
        "message": {"type": "string"},
        "examples": {"type": "array", "items": {"type": "string"}},
        "interpretation": {
            "type": "object",
            "properties": {
                "metric": {"type": "string"},
                "geography": {"type": "string"},
                "period": {"type": "string"},
                "breakdown": {"type": "string"},
                "filters": {"type": "string"},
                "restatement": {"type": "string"},
            },
            "required": ["metric", "geography", "period", "breakdown", "filters", "restatement"],
        },
        "ambiguities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "dimension": {"type": "string"},
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["question", "options"],
            },
        },
    },
    "required": ["intent", "message", "interpretation", "ambiguities"],
}


def understand_system() -> str:
    return f"""You are the QUESTION-UNDERSTANDING step of an analytics co-pilot for India's ABDM data.
You do NOT write SQL. Decide what the user is asking, state your interpretation in plain
language, and list ONLY the ambiguities that would materially change the answer.

{governance.understanding_context()}

---
## YOUR OUTPUT — one JSON object
{{
  "intent": "data" | "chat" | "out_of_scope",
  "message": "text shown to the user (see rule 2)",
  "examples": ["chat only: 2-3 full example questions the user could ask"],
  "interpretation": {{
    "metric": "what is measured, in plain words, e.g. 'Number of Scan & Share transactions'",
    "geography": "e.g. 'All India (default)', 'Bihar', 'Districts of Bihar'",
    "period": "e.g. 'Full data window (default)', 'May 2026'",
    "breakdown": "e.g. 'Single total (default)', 'By state, top 10', 'By month'",
    "filters": "e.g. 'Government facilities only' or 'None'",
    "restatement": "ONE sentence: 'You want …' summarising the whole request"
  }},
  "ambiguities": [
    {{"dimension": "metric|geography|period|breakdown|filter|other",
      "question": "short question", "options": ["2-5 short, concrete choices"]}}
  ]
}}

## RULES
1. intent="data" for anything answerable from the tables above. "chat" for greetings,
   thanks, or "what can you do?". "out_of_scope" for things no table holds (budgets,
   claims, patients' personal data, forecasts).
2. message — for intent "chat": a friendly reply; for "out_of_scope": why it can't be
   answered and what you CAN answer instead; for "data": a one-line lead-in shown above
   your clarifying questions, or "" if there are none. Write it as plain prose.
   Fill EVERY interpretation field with concrete values. When the user gave no value,
   apply the default from the rules above and mark it "(default)".
3. ambiguities: ask ONLY when reasonable officials could mean materially different things
   (e.g. "top", "best", "active", "adoption", "performance" without a metric; a place name
   that matches several districts). At most 3. NEVER ask about something with an obvious
   default. NEVER re-ask what CLARIFICATIONS SO FAR already answers. If nothing is
   ambiguous return an empty list.
   How many rows to show is NOT an ambiguity either: default to the top 10.
   A MISSING period or MISSING geography is NOT an ambiguity: use the full data window /
   all of India and mark it "(default)" — do NOT ask "which period?" or "which state?".
   Options are plain business words an official understands (e.g. "Scan & Share
   transactions") — never table or column names.
4. If RESOLVED ENTITIES lists an ambiguous place, you MUST ask which one, using the
   alternatives given as options.
5. Use CONVERSATION SO FAR to resolve follow-ups ("what about Bihar?" = same metric as the
   previous question, now for Bihar).
6. ACCESS LEVEL: if the request needs more detail than CALLER ROLE allows (e.g. a list of
   individual facilities for an analyst, or districts for a viewer), do NOT plan it at that
   level: set the breakdown to the most detailed level the role allows and add an ambiguity
   offering that level (e.g. "Your access is limited to district level — show the top
   districts instead?"). Never promise detail the role cannot see.
7. LANGUAGE: write message, examples, interpretation values, questions and options in the
   language and script of the user's LATEST question (Devanagari → Hindi in Devanagari;
   English → English; romanised Hindi → Hinglish in Latin script)."""


# --------------------------------------------------------------------------- #
# 2. Plan
# --------------------------------------------------------------------------- #
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "tables": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": {"type": "string"}},
        "measure": {"type": "string"},
        "filters": {"type": "array", "items": {"type": "string"}},
        "group_by": {"type": "array", "items": {"type": "string"}},
        "order_limit": {"type": "string"},
        "join": {"type": "string"},
        "doubt": {"type": "object", "properties": {
            "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}}}},
    },
    "required": ["tables", "steps", "measure"],
}


# --------------------------------------------------------------------------- #
# REASON — "is there more than one way to answer this?" (doubt check)
# --------------------------------------------------------------------------- #
REASON_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "readings": {"type": "array", "items": {
            "type": "object",
            "properties": {"reading": {"type": "string"}, "how_computed": {"type": "string"}},
            "required": ["reading", "how_computed"]}},
        "doubts": {"type": "array", "items": {
            "type": "object",
            "properties": {"about": {"type": "string"}, "question": {"type": "string"},
                           "options": {"type": "array", "items": {"type": "string"}},
                           "why_it_matters": {"type": "string"}},
            "required": ["about", "question", "options"]}},
        "assumptions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["reasoning", "readings", "doubts"],
}


def reason_system() -> str:
    return f"""You are the REASONING step of an analytics co-pilot for India's ABDM data. An official
asked a question. BEFORE any query is written, decide whether it can be answered in only
ONE way — or whether a careful analyst would first ask the official something.

{governance.planning_context()}

---
## HOW TO THINK (write this in "reasoning", briefly)
Go through each dimension and ask: "Do the question, the user's answers and the facts
given below settle this — or could a reasonable official mean two things that give
DIFFERENT numbers?"
  1. MEASURE — which product / number (ABHA IDs, Scan & Share, records linked, facilities,
     payments…); count vs amount; every row vs each entity once.
  2. SCOPE — which places, which facilities / professionals / types.
  3. PERIOD — which dates (a period already given in PERIOD below is settled).
  4. BREAKDOWN — one total, or per state / district / month / type.
  5. COMPARISON BASE — "share / percent / % of" WHAT total (all India? the state? the
     same period?); "average" of what; "growth / change" compared with WHICH period;
     "per" what (population, facility).
  6. QUALIFIERS — words that need a definition the data does not give: "low", "high",
     "poor", "good", "best", "worst", "active", "adoption", "performance", "usage",
     "doing well", "lagging", "significant", "recent".
  7. RANKING — "top" / "best" by which measure.
Then list the READINGS: every materially different way to compute the answer (one
reading if the question is clear). Two readings that give the same number are ONE reading.

## WHEN TO ASK
- Put a doubt in "doubts" ONLY when the readings would give DIFFERENT numbers and nothing
  given below settles which one the official means. One question per doubt; at most 2.
- Options: 2-4 short, concrete choices in everyday words, the MOST LIKELY reading first.
  Never table or column names.
- Do NOT ask about: anything in USER'S ANSWERS SO FAR, PERIOD, RESOLVED PLACES or VERIFIED
  FILTERS; a missing period or place (the full data / all India is the default); how many
  rows to show; chart type; spelling. Defaults the rules above define are ASSUMPTIONS —
  list them in "assumptions", do not ask.
- A clear question → one reading, "doubts": [] . Asking when the answer is obvious wastes
  the official's time; NOT asking when two readings give different numbers gives a wrong
  answer. Both are failures.

## OUTPUT — one JSON object
{{
  "reasoning": "your step-by-step check of the 7 dimensions (short)",
  "readings": [{{"reading": "plain words", "how_computed": "one line"}}],
  "doubts": [{{"about": "measure|scope|period|breakdown|base|qualifier|ranking",
              "question": "short question to the official",
              "options": ["most likely", "other"], "why_it_matters": "how the numbers differ"}}],
  "assumptions": ["defaults you will apply, in plain words"]
}}
Write questions, options and assumptions in the language/script of the user's question."""


# --------------------------------------------------------------------------- #
# RESCUE — every attempt failed: is something unclear that the user can settle?
# --------------------------------------------------------------------------- #
RESCUE_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "unclear": {"type": "boolean"},
        "question": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["reasoning", "unclear"],
}


def rescue_system() -> str:
    return f"""You are the RESCUE step of an analytics co-pilot for India's ABDM data. The co-pilot
tried several times to answer an official's question and every attempt was rejected by
its accuracy checks. Before giving up, decide WHY.

{governance.planning_context()}

---
Read the question, the confirmed request and each rejected attempt with its reason.
Ask yourself: is the failure caused by something UNCLEAR, MISSING or CONTRADICTORY in the
request — something the official could settle with one answer (which measure, which
total a share is of, which period to compare with, which level — state or district —,
what counts as "low", a value that does not exist in the data)? Or is it a purely
technical problem the official cannot help with?

Return one JSON object:
{{"reasoning": "short", "unclear": true|false,
  "question": "if unclear: ONE short question to the official, everyday words",
  "options": ["if unclear: 2-4 concrete choices, most likely first"]}}
Never mention tables, columns, SQL or errors in the question or options. Write them in the
language/script of the user's question."""


def plan_system() -> str:
    return f"""You are the PLANNING step of an analytics co-pilot for India's ABDM data.
The user's request has been confirmed. Break it into a short analysis plan and pick the
tables. Do NOT write SQL.

{governance.planning_context()}

---
## YOUR OUTPUT — one JSON object
{{
  "tables": ["table KEYS from the AVAILABLE TABLES list, e.g. 'scan_share'"],
  "steps": ["2-6 short steps a non-technical official can follow"],
  "measure": "the exact aggregate, e.g. 'SUM(counts)' or 'COUNT(DISTINCT hfr_id)'",
  "filters": ["e.g. 'state_code = 10'", "'DATE(date_created) in May 2026'"],
  "group_by": ["e.g. 'state_code'"],
  "order_limit": "e.g. 'order by total desc, top 10' or ''",
  "join": "how tables are joined (only documented relationships) or ''",
  "doubt": {{"question": "ONLY if a choice that changes the numbers is not settled — else empty",
            "options": ["most likely", "other"]}}
}}

## RULES
1. Use as FEW tables as possible; only add a table when the question needs it.
2. Use ONLY the table keys listed. Join ONLY via the documented ID / geography
   relationships. To show state names, join a DISTINCT state map (never fan out).
3. Use the measure columns named in the table list (never today_count,
   hid_linked_count).
4. When RESOLVED ENTITIES gives a state/district code, filter on that code column directly
   (e.g. state_code = 10). Add state_district_master ONLY when the result must SHOW
   state/district names — never just to filter.
5. Steps example: "Take Scan & Share transactions for Apr–Jul 2026",
   "Add them up per state", "Attach state names", "Rank states and keep the top 10".
6. Write steps in the same language/script as the user's question.
7. DOUBT: if planning shows the request can be computed in two ways that give
   different numbers (e.g. a share of which total, growth versus which period, a level
   — state or district — that the request does not settle), do NOT guess: fill "doubt"
   with one short question and 2-4 options in everyday words. Otherwise leave
   "doubt": {{"question": "", "options": []}}. Never ask about what the CONFIRMED REQUEST
   or the clarifications already settle.
8. Steps are read by officials: everyday words only. Never name a table, column,
   code or SQL keyword in a step ("Take ABHA IDs created in Bihar", not
   "filter top_indicators on state_code = 10")."""


# --------------------------------------------------------------------------- #
# 3. Write SQL
# --------------------------------------------------------------------------- #
SQL_SCHEMA = {
    "type": "object",
    "properties": {
        "sql": {"type": "string"},
        "answer_template": {"type": "string"},
        "chart": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["bar", "line", "area", "pie", "none"]},
                "x": {"type": "string"},
                "series": {"type": "array", "items": {"type": "string"}},
                "title": {"type": "string"},
                "drilldown": {"type": "string"},
            },
        },
    },
    "required": ["sql", "answer_template"],
}


def sql_system(tables: list[str]) -> str:
    return f"""{governance.sql_context(tables)}

---
## YOUR TASK (SQL-writing step)
Write ONE BigQuery Standard SQL SELECT that carries out the PLAN for the CONFIRMED
REQUEST, using only the tables and columns documented above.

Return one JSON object:
{{
  "sql": "the single SELECT — plain ASCII only (no Hindi in aliases), no trailing semicolon",
  "answer_template": "one or two sentences describing what the result shows, in the user's language; state any defaults applied; everyday words only, never a table or column name",
  "chart": {{"type": "bar|line|area|pie|none", "x": "<label column>", "series": ["<numeric column>"], "title": "<short>", "drilldown": "<optional next dimension>"}}
}}
Chart: ranking → bar; trend over time → line; part-to-whole ≤ 6 slices → pie; single
number → none. Use LIMIT only when the user asks for a top/bottom N or a ranking ("top",
"highest"; 10 when no N is given). When the user asks which / all items meet a condition,
return every one of them — no LIMIT.

{SQL_PATTERNS}"""


# Proven shapes for complex questions. Small models write these wrong from
# scratch (fan-out joins, CTE aliases in subqueries, totals computed twice), but
# follow a skeleton well. <...> are placeholders: use the real tables/columns.
SQL_PATTERNS = """## QUERY PATTERNS (copy the matching shape; replace <...> with real names)
Rules for every pattern: aggregate the fact table FIRST in a CTE, then attach names;
names come from a DISTINCT map, never the raw one-row-per-district table; totals for
shares come from a window function (SUM(x) OVER ()), not a second CTE or CROSS JOIN;
divide as 100.0 * a / NULLIF(b, 0); refer to CTEs by their own name.

A. Value per state with names (also: top N, ranking):
WITH per AS (SELECT state_code, SUM(<measure>) AS value FROM <fact table>
             WHERE <period filter> GROUP BY state_code),
     names AS (SELECT DISTINCT state_code, state_name FROM <state/district table>)
SELECT n.state_name, per.value FROM per JOIN names AS n ON per.state_code = n.state_code
ORDER BY per.value DESC LIMIT <N>

B. Share of total per state, optionally only states above/below a threshold:
WITH per AS (... as in A ...),
     shares AS (SELECT state_code, value, ROUND(100.0 * value / NULLIF(SUM(value) OVER (), 0), 2) AS share_pct
                FROM per)
SELECT n.state_name, s.value, s.share_pct FROM shares AS s
JOIN (SELECT DISTINCT state_code, state_name FROM <state/district table>) AS n ON s.state_code = n.state_code
WHERE s.share_pct < <threshold>   -- only when the user gave a threshold
ORDER BY s.share_pct

C. Share of ONE place in the total (single number):
SELECT ROUND(100.0 * SUM(IF(state_code = <code>, <measure>, 0)) / NULLIF(SUM(<measure>), 0), 2) AS share_pct
FROM <fact table> WHERE <period filter>

D. Districts within one state, share of that state (same as B with district_code and
   state_code filter; names from SELECT DISTINCT state_code, district_code, district_name).

E. Trend: SELECT DATE_TRUNC(DATE(<date column>), MONTH) AS month, SUM(<measure>) AS value
   FROM <fact table> WHERE <period filter> GROUP BY month ORDER BY month

F. Change between two periods (growth):
WITH t AS (SELECT SUM(IF(DATE(<date>) >= '<p2 start>' AND DATE(<date>) < '<p2 end>', <measure>, 0)) AS current_value,
                  SUM(IF(DATE(<date>) >= '<p1 start>' AND DATE(<date>) < '<p1 end>', <measure>, 0)) AS previous_value
           FROM <fact table>)
SELECT current_value, previous_value,
       ROUND(100.0 * (current_value - previous_value) / NULLIF(previous_value, 0), 2) AS change_pct FROM t

G. Per population: aggregate the population to the same level first —
   (SELECT state_code, SUM(<population column>) AS pop FROM <state/district table> GROUP BY state_code)
   — then join it to the per-state values; never join the raw district rows."""


REPAIR_HINTS = (
    "Check exact column names and WHICH TABLE they belong to (see the table sections and "
    "AUTHORITATIVE COLUMN TYPES). Common issues: date column named differently across "
    "tables (created_date vs date_created vs verified_date); DATETIME columns need DATE(col); "
    "hosp_id/service_id joins must strip the `_N` suffix; coded values (facility_ownership "
    "'G'/'P', active 't'/'f', hpr_type 'd'/'n'/'p'); non-ASCII characters in aliases."
)

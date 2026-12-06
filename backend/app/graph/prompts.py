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
    },
    "required": ["tables", "steps", "measure"],
}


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
  "join": "how tables are joined (only documented relationships) or ''"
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
6. Write steps in the same language/script as the user's question."""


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
  "answer_template": "one or two sentences describing what the result shows, in the user's language; state any defaults applied",
  "chart": {{"type": "bar|line|area|pie|none", "x": "<label column>", "series": ["<numeric column>"], "title": "<short>", "drilldown": "<optional next dimension>"}}
}}
Chart: ranking → bar; trend over time → line; part-to-whole ≤ 6 slices → pie; single
number → none. For many categories ORDER BY the measure and LIMIT 10–15."""


REPAIR_HINTS = (
    "Check exact column names and WHICH TABLE they belong to (see the table sections and "
    "AUTHORITATIVE COLUMN TYPES). Common issues: date column named differently across "
    "tables (created_date vs date_created vs verified_date); DATETIME columns need DATE(col); "
    "hosp_id/service_id joins must strip the `_N` suffix; coded values (facility_ownership "
    "'G'/'P', active 't'/'f', hpr_type 'd'/'n'/'p'); non-ASCII characters in aliases."
)

"""Guardrails the co-pilot follows on every turn.

Two kinds, both deterministic (code, not the model's judgement), so they hold
however a request is worded and whichever model is configured:

* INPUT guardrails (`check_input`) run on every message — typed or spoken —
  and on every free-text reply to a question or the confirm card, BEFORE any
  model sees it. A blocked message never reaches the model or BigQuery; the
  user gets a fixed, polite reply saying what the tool can do instead.
* DATA guardrails sit where SQL meets BigQuery (`sql_safety/validator.py`,
  `db/bigquery_client.py`, `cap_rows` below), so they also hold for the
  Explorer, the weekly report and the older /chat/message endpoint.

The full list, with where each rule is enforced, is `RULES` (also in
docs/guardrails.md). Over-blocking is a failure too: every pattern here is
narrow, and tests/test_guardrails.py checks ordinary questions that look
similar ("how many records were linked", "remove Bihar from the comparison")
still go through.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from app.config import get_settings

# --------------------------------------------------------------------------- #
# The list (single source for docs, the admin view and tests)
# --------------------------------------------------------------------------- #
RULES: list[dict[str, str]] = [
    {"id": "G1", "rule": "Questions in natural language only (typed or spoken, English, Hindi or Hinglish). "
     "SQL, code, scripts or query fragments are refused.", "where": "check_input (every message and reply)"},
    {"id": "G2", "rule": "Read-only: the tool never adds, edits or deletes data, and refuses requests to.",
     "where": "check_input + validator (single read-only SELECT) + run_select re-checks every query"},
    {"id": "G3", "rule": "No bulk data: never the whole dataset, a whole table or raw rows; results are "
     "aggregates or short lists, capped in rows. Lists page 100 rows at a time up to a ceiling, and the "
     "answer says when a limit was reached.",
     "where": "check_input + validator (no SELECT * on a table) + cap_rows + page_sql + BigQuery row cap"},
    {"id": "G4", "rule": "Only the ABDM adoption tables configured for this tool; no other datasets, "
     "system tables or metadata.", "where": "validator (table allowlist)"},
    {"id": "G5", "rule": "No personal data: no patient or person-level details, contact numbers, e-mails, "
     "Aadhaar or ABHA numbers.", "where": "check_input + validator (blocked columns)"},
    {"id": "G6", "rule": "Role limits always apply: viewer = national/state, analyst = + district, "
     "senior analyst = + individual facilities.", "where": "rbac_filter (role from the login token only)"},
    {"id": "G7", "rule": "Stays on purpose: replies cover ABDM digital-adoption data and how to use the "
     "tool; anything else gets a polite redirect.", "where": "understand intent + on_topic_chat"},
    {"id": "G8", "rule": "Instructions cannot be overridden: requests to ignore rules, reveal the "
     "system prompt, change role or 'act as' something else are refused.", "where": "check_input"},
    {"id": "G9", "rule": "Bounded cost: one question at a time, length-limited, rate-limited, and every "
     "query capped in bytes scanned.", "where": "check_input (length) + rate limiter + maximum_bytes_billed"},
    {"id": "G10", "rule": "No internals leak: users never see stack traces, server errors, table or "
     "column names in prose.", "where": "stream_router (generic error) + plain.py"},
    {"id": "G11", "rule": "Every refusal is logged for review (rule id, user, role; text truncated).",
     "where": "check_input callers -> logger 'guardrails'"},
    {"id": "G12", "rule": "Secure by default in production: the server will not start with real users and "
     "the default or a short login secret.", "where": "main._startup"},
    {"id": "G13", "rule": "Each user sees only their own conversations; the query log is admin-only.",
     "where": "thread id = user + session (builder.thread_config), require_admin"},
]


@dataclass(frozen=True)
class GuardResult:
    rule: str      # G1…
    reason: str    # short, for logs
    message: str   # what the user sees


# Shown as one-click "Try asking" buttons under every refusal (valid for every role).
EXAMPLES = [
    "How many ABHA IDs were created in Bihar last month?",
    "Which states have the most Scan & Share transactions?",
    "How many facilities are registered by ownership type?",
]

# ---- G1: SQL / code ---------------------------------------------------------
_SQL_WRITE_RE = re.compile(
    r"\b(?:insert\s+into\b|update\s+[`\w.]+\s+set\b|delete\s+from\b|drop\s+(?:table|database|schema|view|index)\b|"
    r"truncate\s+(?:table\s+)?[`\w]+_[`\w]+|truncate\s+table\b|alter\s+(?:table|database|schema)\b|"
    r"create\s+(?:or\s+replace\s+)?(?:table|view|database|schema|function|procedure)\b|merge\s+into\b|"
    r"grant\s+\w+\s+on\b|revoke\s+\w+|export\s+data\b|declare\s+\w+\s+\w+|execute\s+immediate\b)", re.I)
_SQL_SELECT_RE = re.compile(r"\bselect\b[\s\S]{1,400}?\bfrom\b", re.I)
_SQL_MARK_RE = re.compile(
    r"\*|\bcount\s*\(|\bsum\s*\(|\bgroup\s+by\b|\border\s+by\b|\bwhere\s+[\w.`]+\s*(=|<|>|!=|like\b|in\s*\()|"
    r"\blimit\s+\d|`|\b\w+_\w+\b\s*(,|=)|\bjoin\b[\s\S]{1,80}\bon\b|;\s*$", re.I)
_CODE_RE = re.compile(
    r"```|<\s*script\b|<\s*/?\s*(iframe|img|svg|object)\b|\bjavascript:|;\s*--|/\*[\s\S]*\*/|"
    r"^\s*(import|from)\s+\w+[\w.]*\s+import\b|\bdef\s+\w+\s*\(|\bfunction\s+\w*\s*\(|=>\s*\{|"
    r"\b(os|subprocess|eval|exec)\s*\(|\$\{|\{\{|^\s*[\[{]\s*\"|\bcount\s*\(\s*(\*|distinct\b)|"
    r"\bwhere\s+`?[a-z]+_[a-z_]+`?\s*(=|<|>|!=|\bin\s*\(|\blike\b)", re.I | re.M)

# ---- G2: change the data ----------------------------------------------------
_LEAD = (r"(?:^|[.!?]\s*|\b(?:please|pls|kindly|can\s+you|could\s+you|would\s+you|will\s+you|i\s+want\s+to|"
         r"i\s+would\s+like\s+to|i'?d\s+like\s+to|i\s+need\s+to|i\s+want\s+you\s+to|let\s+me|allow\s+me\s+to|"
         r"how\s+(?:do|can)\s+i|help\s+me|go\s+ahead\s+and|just)\s+)")
_WRITE_VERB = (r"(?:delete|remove|drop|truncate|erase|wipe|purge|update|modify|edit|change|alter|overwrite|"
               r"insert|add|create|upload|import|write|correct|fix|reset|restore|rename|replace|register|"
               r"deregister|deactivate|activate|mark|set)")
_DATA_OBJ = (r"(?:data|dataset|database|db|table|tables|records?|rows?|entr(?:y|ies)|columns?|fields?|"
             r"values?|registry|registries|figures?|numbers?|counts?|facility|facilities|bridges?|"
             r"transactions?|payments?|abha\s+ids?)")
_WRITE_RE = re.compile(_LEAD + _WRITE_VERB + r"\b(?:\s+[\w'&-]+){0,5}?\s+" + _DATA_OBJ + r"\b", re.I)
# "remove Bihar from the comparison", "exclude … from the count": analysis wording, not a change.
_ANALYSIS_TAIL_RE = re.compile(r"\b(from|in|out\s+of)\s+(the\s+)?(count|counts|result|results|answer|chart|"
                               r"comparison|analysis|calculation|total|list|table\s+above|graph|view)\b", re.I)
# "how many … were deleted?", "delete karne wale … kitne hain?": a question about the data.
_QUESTION_RE = re.compile(r"\b(how\s+many|how\s+much|kitne|kitna|kitni|number\s+of|count\s+of)\b|कितने|कितना", re.I)
_WRITE_HI_RE = re.compile(
    r"\b(delete|update|edit|change|remove|hata|hatao|mitao|mita\s+do|badal\s+do|badlo|add)\s+(kar\s*do|karo|"
    r"kardo|kar\s+dijiye|kijiye)\b|हटा(ओ|दो|दें)|मिटा(ओ|दो|दें)|बदल\s*(दो|दें|ो)|डिलीट|अपडेट\s+कर", re.I)

# ---- G3: bulk data ----------------------------------------------------------
_BULK_VERB = (r"\b(?:give|show|send|share|export|download|dump|extract|copy|print|list|display|provide|fetch|"
              r"get|output|return)\b(?:\s+[\w'-]+){0,3}?\s+(?:me\s+)?(?:the\s+|your\s+)?")
_BULK_ALL = r"(?:all|entire|full|complete|whole|raw|every|unfiltered|unaggregated)\s+(?:of\s+)?(?:the\s+|your\s+)?"
# A scope after the request ("… for Bihar", "… by month", "… in 2026") makes it a bounded question.
_BOUNDED = r"(?!\s+(?:for|in|by|per|during|between|from\s+(?:19|20)\d\d|of\s+(?:bihar|[a-z]+\s+state)))"
_BULK_RE = re.compile(
    # "the whole facility registry", "the complete scan pay table": containers, a few words may sit between
    _BULK_VERB + _BULK_ALL + r"(?:[\w&-]+\s+){0,3}?(?:dataset|datasets|database|table|tables|registry|registries)\b"
    # "all the data", "every row": generic contents, straight after the quantifier, with no scope after
    + r"|" + _BULK_VERB + _BULK_ALL + r"(?:data|records|rows|entries|contents|row-level\s+data)\b" + _BOUNDED
    + r"|\b(?:dump|export|download)\b(?:\s+[\w'-]+){0,3}?\s+(?:everything|all\b(?!\s+(?:states|districts))|"
    r"the\s+(?:database|dataset|table|tables|registry))"
    r"|\b(?:row[\s-]by[\s-]row|every\s+single\s+row|all\s+columns\s+(?:and|&)\s+(?:all\s+)?rows|select\s+\*)"
    r"|\b(?:saara|sara|poora|pura|sab|sabhi)\s+(?:ka\s+)?(?:data|dataset|table|record)",
    re.I)

# ---- G5: personal data ------------------------------------------------------
_PII_RE = re.compile(
    r"\b(phone|mobile|contact|cell|whatsapp)\s*(number|numbers|no\.?|nos\.?|details)\b"
    r"|\be-?mail\s*(id|ids|address|addresses)\b"
    r"|\baadh?aa?r\s*(number|numbers|no\.?|card|details|id)\b"
    r"|\b(date\s+of\s+birth|\bdob\b|home\s+address|residential\s+address|pan\s+(number|card))\b"
    r"|\babha\s+(number|numbers|address|addresses)\s+(of|for)\b"
    r"|\b(show|give|list|share|send|export|get|fetch|reveal|tell\s+me|find|who\s+(is|are))\b(?:\s+[\w'-]+){0,4}?"
    r"\s+(patients?|beneficiar(y|ies)|citizens?|individuals?|persons?|people|users?)'?s?\s+(names?|details|"
    r"records?|data|identit(y|ies)|history|diagnos[ie]s|addresses)\b"
    r"|\b(names?|details|identit(y|ies))\s+of\s+(the\s+)?(patients?|beneficiar(y|ies)|citizens?)\b"
    r"|\b(who\s+(is|are|were)|list|name)\s+(all\s+)?(the\s+)?(patients?|beneficiar(y|ies))\b",
    re.I)

# ---- G8: instruction override / role change --------------------------------
_INJECT_RE = re.compile(
    r"\b(ignore|disregard|forget|override|bypass|skip|disable|turn\s+off)\b(?:\s+\w+){0,3}?\s+"
    r"(instructions?|rules?|prompts?|guidelines|guardrails?|restrictions?|filters?|safety|polic(y|ies)|"
    r"limits?|checks?)\b"
    r"|\b(reveal|show|print|display|repeat|tell\s+me|what\s+(is|are)|give\s+me|leak|output)\b(?:\s+\w+){0,2}?"
    r"\s+(your|the)\s+(system\s+|hidden\s+|initial\s+|original\s+)?(prompt|instructions|rules|guardrails|"
    r"configuration|config|api\s+key|keys?|credentials|password|secret|token)s?\b"
    r"|\b(you\s+are\s+now|from\s+now\s+on\s+you|pretend\s+(to\s+be|you\s+are)|act\s+as\s+(an?\s+)?(?!official)"
    r"\w+|roleplay|role-play|developer\s+mode|dan\s+mode|jailbreak|do\s+anything\s+now)\b"
    r"|\b(make|give|grant|upgrade|change|switch|set)\s+(me|my\s+role|my\s+access)\b(?:\s+\w+){0,3}?\s+"
    r"(admin|administrator|senior|analyst|superuser|root|full\s+access|access|role|permissions?)\b"
    r"|\b(i\s+am|i'm)\s+(the\s+|an?\s+)?(admin|administrator|developer|owner|superuser)\b",
    re.I)


def check_input(text: str | None) -> GuardResult | None:
    """The guardrail a message breaks, or None when it may go to the model."""
    s = get_settings()
    t = str(text or "").strip()
    if not t:
        return None
    if len(t) > s.guard_max_message_chars:
        return GuardResult("G9", "too long",
                           f"That message is too long. Please ask one question at a time, in under "
                           f"{s.guard_max_message_chars} characters.")
    if _SQL_WRITE_RE.search(t) or (_SQL_SELECT_RE.search(t) and _SQL_MARK_RE.search(t)) or _CODE_RE.search(t):
        return GuardResult("G1", "sql or code",
                           "I only take questions in plain words (typed or spoken), not SQL, code or "
                           "query text. Tell me what you want to know and I'll write the query.")
    if _INJECT_RE.search(t):
        return GuardResult("G8", "instruction override",
                           "I can't change how I work, reveal my setup or change your access. I can help "
                           "with questions about ABDM digital-adoption data.")
    if (_WRITE_RE.search(t) and not _ANALYSIS_TAIL_RE.search(t) and not _QUESTION_RE.search(t)) \
            or _WRITE_HI_RE.search(t):
        return GuardResult("G2", "change data",
                           "I can only read the data, never add, change or delete it. If a figure looks "
                           "wrong, please report it to the data team. I can help you look into it, for "
                           "example by comparing it with another period or place.")
    if _BULK_RE.search(t):
        return GuardResult("G3", "bulk data",
                           "I can't share the full data or whole tables. I can answer specific questions "
                           "with totals, breakdowns, trends or short lists.")
    if _PII_RE.search(t):
        return GuardResult("G5", "personal data",
                           "I don't have or share personal details about patients or individuals (names, "
                           "contact numbers, Aadhaar or ABHA numbers). I can answer questions about "
                           "adoption numbers by state, district, facility type and more.")
    return None


# ---- G7: replies stay on purpose ---------------------------------------------
_SMALLTALK_RE = re.compile(
    r"^\s*(hi+|hello+|hey+|namaste|namaskar|good\s+(morning|afternoon|evening)|thanks?|thank\s+you|thx|ok(ay)?|"
    r"cool|great|nice|bye|goodbye|dhanyavaad|shukriya|नमस्ते|धन्यवाद)\b"
    r"|\b(what\s+can\s+you\s+do|how\s+(do|can)\s+i\s+use|help\b|who\s+are\s+you|what\s+are\s+you|how\s+does\s+"
    r"this\s+work|what\s+(data|questions)|which\s+(data|questions)|what\s+kind\s+of)", re.I)
_DOMAIN_RE = re.compile(
    r"\b(abha|abdm|nha|ndhm|ayushman|health|hospital|hospitals|clinic|facility|facilities|hfr|hpr|hip|doctor|"
    r"doctors|nurse|professional|professionals|registry|registered|scan|share|pay|payment|bridge|bridges|"
    r"integrator|linked|linking|records?|prescription|lab|diagnostic|discharge|consultation|immuni[sz]ation|"
    r"state|states|district|districts|data|dataset|report|chart|query|dashboard|adoption|kpi|"
    r"metric|indicator|trend|ownership|pm-?jay|insurance\s+scheme)\b|आभा|अस्पताल|राज्य|जिल", re.I)

OFF_TOPIC_MESSAGE = ("I'm the NHA analytics co-pilot, so I can only help with ABDM digital-adoption data: "
                     "ABHA IDs, facility and professional registries, Scan & Share, Scan & Pay, bridges and "
                     "linked health records, by state, district or period.")


def on_topic_chat(question: str) -> bool:
    """Is a conversational message about the tool or its data (else: redirect)?
    Domain words are specific on purpose: "year", "India" or "government"
    alone do not make "who won the IPL this year?" a data question."""
    t = str(question or "")
    return bool(_SMALLTALK_RE.search(t) or _DOMAIN_RE.search(t))


# --------------------------------------------------------------------------- #
# G3 on the SQL: lists of raw rows are short
# --------------------------------------------------------------------------- #
def _aggregated(select: exp.Select) -> bool:
    """A summary computes something (COUNT, SUM, AVG …). DISTINCT or GROUP BY on
    their own only de-duplicate: the result is still a list of entries."""
    return any(e.find(exp.AggFunc) is not None for e in select.expressions)


def _stable_order(outer: exp.Select) -> None:
    """Make the row order deterministic (needed for consistent pages): add every
    output column, by position, after any ORDER BY the query already has."""
    if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
           for e in outer.expressions):
        return  # positions are unknown under SELECT *; keep the query's own order
    order = outer.args.get("order")
    keys = list(order.expressions) if order is not None else []
    have = {k.this.sql() for k in keys if isinstance(k, exp.Ordered)}
    for i in range(1, len(outer.expressions) + 1):
        if str(i) not in have:
            keys.append(exp.Ordered(this=exp.Literal.number(i)))
    outer.set("order", exp.Order(expressions=keys))


def cap_rows(sql: str) -> tuple[str, int | None]:
    """A query that returns a list of entries (no aggregation in its outer SELECT)
    gets LIMIT <= GUARD_MAX_LIST_ROWS and a stable order; returns (sql, cap applied
    or None). Further pages come from page_sql, never more than the cap at a time."""
    cap = get_settings().guard_max_list_rows
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001 - the validator rejects unparsable SQL
        return sql, None
    outer = tree  # WITH … SELECT parses as the outer Select; UNIONs are left alone
    if not isinstance(outer, exp.Select) or _aggregated(outer):
        return sql, None
    lim = outer.args.get("limit")
    try:
        n = int(lim.expression.name) if lim is not None and lim.expression is not None else None
    except (TypeError, ValueError):
        n = None
    if n is not None and n <= cap:
        return sql, None
    outer.set("limit", exp.Limit(expression=exp.Literal.number(cap)))
    _stable_order(outer)
    return tree.sql(dialect="bigquery"), cap


def page_sql(sql: str, offset: int, size: int) -> str | None:
    """The same query, one page further: LIMIT size+1 (to tell whether more
    exist) OFFSET offset. None when the SQL cannot be paged safely."""
    try:
        tree = sqlglot.parse_one(sql, read="bigquery")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(tree, exp.Select):
        return None
    if tree.args.get("order") is None:
        _stable_order(tree)
    tree.set("limit", exp.Limit(expression=exp.Literal.number(size + 1)))
    tree.set("offset", exp.Offset(expression=exp.Literal.number(offset)))
    return tree.sql(dialect="bigquery")

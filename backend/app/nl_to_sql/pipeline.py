"""The per-turn NL-to-SQL orchestration pipeline (§4.3).

1. Geography / period resolution (semantic layer)
2. Deterministic short-circuits (ambiguous district) -> clarify
3. Context injection + LLM SQL generation
4. SQL safety validation (SELECT-only, PII)
5. RBAC granularity check
6. Read-only execution against BigQuery (one corrective retry on error)
7. Response formatting + analysis
"""
from __future__ import annotations

import re

import logging
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from app.db.bigquery_client import get_bigquery_client
from app.nl_to_sql.client import get_llm_client
from app.nl_to_sql.prompt_builder import build_user_prompt, load_system_prompt
from app.semantic.geography import get_geography
from app.semantic.time_resolver import get_time_resolver
from app.config import get_settings
from app.sql_safety.rbac_filter import check_rbac
from app.sql_safety.validator import validate_sql

logger = logging.getLogger(__name__)

FAILURE_MESSAGE = (
    "I was unable to answer that question. This has been logged for review. "
    "You could try rephrasing, or ask for a broader aggregate which I can "
    "answer reliably."
)


@dataclass
class TurnResult:
    action: str  # "answer" | "clarify" | "out_of_scope" | "chat" | "error"
    answer: str | None = None
    message: str | None = None
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    context_chips: dict[str, Any] = field(default_factory=dict)
    chart: dict[str, Any] | None = None
    options: list[str] = field(default_factory=list)  # quick-reply chips for clarify
    questions: list[dict[str, Any]] = field(default_factory=list)  # multi-question clarify form
    analysis: dict[str, Any] | None = None  # {summary, insights[], trends[]}
    resolved: dict[str, Any] = field(default_factory=dict)
    # internal, for logging
    execution_status: str = "n/a"
    error_message: str | None = None


def resolve_entities(question: str, today: date | None = None) -> dict[str, Any]:
    geo = get_geography()
    time_r = get_time_resolver()

    geo_hits = geo.detect(question)
    time_res = time_r.resolve(question, today=today)

    resolved: dict[str, Any] = {
        "geography": [
            {
                "level": m.level,
                "lgd_code": m.lgd_code,
                "name": m.name,
                "state_code": m.state_code,
                "state_name": m.state_name,
                "name_in_data": m.name_in_data,
                "status": r.status,
                "clarify": r.message,
            }
            for r in geo_hits
            if r.status != "uncertain"
            for m in (r.matches or [None])
            if m is not None
        ],
        # Place words that MAY be a district but may also mean a region
        # ("north east"); the graph's grounding step decides or asks.
        "uncertain_geography": [
            {"text": r.message, "candidates": [f"{m.name}, {m.state_name}" for m in r.matches or []]}
            for r in geo_hits if r.status == "uncertain"
        ],
        "ambiguous_geography": [
            r.message for r in geo_hits if r.status == "ambiguous"
        ],
        "period": None,
    }
    if time_res.status == "resolved":
        resolved["period"] = {
            "start": time_res.start.isoformat(),
            "end": time_res.end.isoformat(),
            "label": time_res.label,
            "outside_data_window": time_res.outside_data_window,
            "note": time_res.note,
        }
    return resolved


def run_turn(
    question: str,
    role: str,
    session_context: dict | None = None,
    today: date | None = None,
    history: list[dict] | None = None,
) -> TurnResult:
    resolved = resolve_entities(question, today=today)

    # ---- Step 2: deterministic short-circuits (semantic layer decisions) ----
    if resolved["ambiguous_geography"]:
        # Offer the alternatives as quick-reply options.
        alt = sorted(
            {
                f"{g['name']}, {g['state_name']}"
                for g in resolved["geography"]
                if g.get("name") and g.get("state_name")
            }
        )
        return TurnResult(
            action="clarify",
            message=resolved["ambiguous_geography"][0],
            options=alt,
            resolved=resolved,
        )

    # ---- Step 3: LLM SQL generation ----
    system_prompt = load_system_prompt()
    user_prompt = build_user_prompt(question, role, session_context, resolved, history)
    llm = get_llm_client()
    try:
        gen = llm.generate_json(system_prompt, user_prompt)
    except Exception as exc:  # noqa: BLE001
        logger.exception("LLM generation failed")
        return TurnResult(
            action="error", message=FAILURE_MESSAGE, error_message=str(exc),
            resolved=resolved,
        )

    action = gen.get("action", "sql")
    chips = _build_chips(resolved, session_context)

    if action in ("clarify", "chat"):
        raw_opts = gen.get("options") or []
        opts = [str(o).strip() for o in raw_opts if str(o).strip()][:5]
        questions = []
        for q in gen.get("questions") or []:
            if isinstance(q, dict) and str(q.get("question") or "").strip():
                q_opts = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()][:6]
                questions.append({"question": str(q["question"]).strip(), "options": q_opts})
            elif isinstance(q, str) and q.strip():
                # chat examples may come as bare strings
                questions.append({"question": q.strip(), "options": []})
        # chat examples may also arrive under an "examples" key
        for ex in gen.get("examples") or []:
            if isinstance(ex, str) and ex.strip():
                questions.append({"question": ex.strip(), "options": []})
        return TurnResult(action=action, message=gen.get("message"),
                          options=opts, questions=questions,
                          resolved=resolved, context_chips=chips)
    if action == "out_of_scope":
        return TurnResult(action="out_of_scope", message=gen.get("message"),
                          resolved=resolved, context_chips=chips)

    sql = (gen.get("sql") or "").strip()
    answer_template = gen.get("answer_template") or ""
    if not sql:
        return TurnResult(action="out_of_scope",
                          message=gen.get("message") or "I couldn't form a query for that.",
                          resolved=resolved, context_chips=chips)

    # For non-English (e.g. Hindi) questions the model sometimes writes a
    # Devanagari column alias into the SQL, which BigQuery rejects with an
    # "Illegal input character" error. Catch it up front and regenerate ASCII SQL
    # (the answer text stays in the user's language; only the SQL must be ASCII).
    if not sql.isascii():
        logger.warning("Non-ASCII SQL generated; regenerating ASCII-only SQL")
        ascii_sql = _regen_ascii_sql(llm, system_prompt, user_prompt, sql)
        if ascii_sql:
            sql = ascii_sql

    # ---- Step 4: SQL safety ----
    v = validate_sql(sql)
    if not v.ok:
        logger.warning("SQL rejected by validator: %s", v.reason)
        return TurnResult(
            action="error", message=FAILURE_MESSAGE, sql=sql,
            execution_status="rejected", error_message=v.reason,
            resolved=resolved, context_chips=chips,
        )

    # ---- Step 5: RBAC ----
    rbac = check_rbac(sql, role)
    if not rbac.allowed:
        return TurnResult(
            action="out_of_scope", message=rbac.reason, sql=None,
            execution_status="rbac_blocked",
            error_message=f"blocked columns: {rbac.blocked_columns}",
            resolved=resolved, context_chips=chips,
        )

    # ---- Step 6: execution (with one corrective retry on error) ----
    bq = get_bigquery_client()
    result = bq.run_select(sql, max_rows=get_settings().bq_max_result_rows)
    if not result.ok:
        logger.warning("Execution error, attempting one corrective retry: %s", result.error)
        fixed = _retry_sql(llm, system_prompt, user_prompt, sql, result.error, role)
        if fixed is not None:
            sql, result = fixed
    if not result.ok:
        logger.warning("Execution error (after retry): %s", result.error)
        return TurnResult(
            action="error", message=FAILURE_MESSAGE, sql=sql,
            execution_status="error", error_message=result.error,
            resolved=resolved, context_chips=chips,
        )

    # ---- Step 7: formatting + analysis ----
    chart = _sanitize_chart(gen.get("chart"), result.columns, result.rows)
    # Second pass: structured analysis of the ACTUAL results (skip trivial
    # single-value answers, where the template already says it).
    analysis = None
    if len(result.rows) >= 2:
        analysis = analyze_results(question, result.columns, result.rows, llm)
    answer = (
        analysis["summary"]
        if analysis and analysis.get("summary")
        else _format_answer(answer_template, result.columns, result.rows)
    )
    return TurnResult(
        action="answer",
        answer=answer,
        sql=sql,
        columns=result.columns,
        rows=result.rows,
        chart=chart,
        analysis=analysis,
        execution_status="success",
        resolved=resolved,
        context_chips=chips,
    )


def _retry_sql(llm, system_prompt, user_prompt, bad_sql, error, role):
    """One corrective retry: feed the failed SQL + BigQuery error back and ask for
    a fix. Returns (sql, QueryResult) if a corrected query runs, else None."""
    fix_prompt = (
        user_prompt
        + "\n\nYOUR PREVIOUS SQL FAILED. Fix it and return the SAME JSON (action=sql).\n"
        + f"Failed SQL:\n{bad_sql}\n\nBigQuery error:\n{error}\n\n"
        + "Check exact column names and WHICH TABLE they belong to (see the table "
        + "sections and the AUTHORITATIVE COLUMN TYPES block). Common issues: a date "
        + "column named differently across tables (created_date vs date_created vs "
        + "verified_date); DATETIME columns needing DATE(col); joining hosp_id/"
        + "service_id without stripping the `_N` suffix (see §10); or non-ASCII "
        + "characters in the SQL (Hindi/Devanagari in an alias — all SQL identifiers "
        + "and aliases MUST be plain ASCII English). Do not reference a column that "
        + "isn't in the table you selected."
    )
    try:
        gen = llm.generate_json(system_prompt, fix_prompt)
    except Exception:  # noqa: BLE001
        return None
    sql2 = (gen.get("sql") or "").strip()
    if not sql2:
        return None
    if not validate_sql(sql2).ok or not check_rbac(sql2, role).allowed:
        return None
    result2 = get_bigquery_client().run_select(sql2, max_rows=get_settings().bq_max_result_rows)
    return (sql2, result2)


def _regen_ascii_sql(llm, system_prompt, user_prompt, bad_sql):
    """Regenerate SQL as pure ASCII when the model emitted non-ASCII identifiers
    (e.g. a Devanagari alias for a Hindi question). Returns the new SQL string, or
    None. The answer_template can stay in the user's language — only SQL must be
    ASCII. Validation/RBAC/execution happen in the normal flow afterwards."""
    prompt = (
        user_prompt
        + "\n\nYOUR PREVIOUS SQL CONTAINED NON-ASCII CHARACTERS (e.g. a Hindi/"
        "Devanagari column alias), which BigQuery rejects. Regenerate the SAME "
        "query with EVERY SQL keyword, table name, column name and alias in plain "
        "ASCII English (e.g. `AS total_transactions`, never a Hindi alias). Keep "
        "answer_template in the user's language. Return the same JSON (action=sql)."
        f"\nPrevious SQL:\n{bad_sql}"
    )
    try:
        gen = llm.generate_json(system_prompt, prompt)
    except Exception:  # noqa: BLE001
        return None
    s = (gen.get("sql") or "").strip()
    return s if (s and s.isascii()) else None


def _build_chips(resolved: dict, session_context: dict | None) -> dict:
    chips: dict[str, Any] = {}
    geos = resolved.get("geography") or []
    if geos:
        chips["geography"] = geos[0]["name"]
    elif session_context and session_context.get("state_name"):
        chips["geography"] = session_context["state_name"]
    period = resolved.get("period")
    if period:
        chips["period"] = period["label"]
    elif session_context and session_context.get("period_label"):
        chips["period"] = session_context["period_label"]
    return chips


_ANALYSIS_SYSTEM = (
    "You are a senior data analyst for India's ABDM (Ayushman Bharat Digital "
    "Mission) — health facility/professional registries, ABHA creation, "
    "health-record linking, and Scan & Share / Scan & Pay adoption. You are "
    "given the ACTUAL results of a database query. Analyse the "
    "numbers and return a JSON object with keys: "
    '{"summary": string, "insights": string[], "trends": string[]}. '
    "Rules: base EVERY statement strictly on the data provided — cite specific "
    "categories and figures (largest/smallest, totals, shares/percentages, notable "
    "gaps or concentration). Give 2–4 `insights`, each one concise sentence. Put "
    "items in `trends` ONLY if there is a time or naturally ordered dimension "
    "(otherwise return an empty list). Never invent data not present. LANGUAGE — "
    "MIRROR THE SCRIPT of the user's question: Devanagari characters in the "
    "question → write in Hindi Devanagari (do NOT romanize); Latin English → "
    "English; Latin Hindi/mixed (Hinglish) → Hinglish in Latin. Devanagari in → "
    "Devanagari out; Latin in → Latin out. Write for officials: never mention "
    "table names, column names, codes or SQL — describe the data in everyday "
    "words (e.g. 'ABHA IDs created', not 'overall_count')."
)


def analyze_results(
    question: str, columns: list[str], rows: list[dict], llm
) -> dict[str, Any] | None:
    """Second pass: turn the fetched rows into a structured summary + insights.

    Sends up to 50 rows (results are usually small aggregates) back to the LLM.
    Results never contain PII (the safety layer forbids PII columns), so this is
    safe to send. Returns None on any failure so the turn still succeeds."""
    import json

    sample = rows[:50]
    dev = any("ऀ" <= ch <= "ॿ" for ch in (question or ""))
    lang_note = (
        "Write summary/insights/trends in DEVANAGARI (Hindi) script — the question "
        "is in Devanagari; do NOT romanize."
        if dev
        else "Write in Latin script matching the question (English or Hinglish); no Devanagari."
    )
    user = (
        f"User question: {question}\n"
        f"{lang_note}\n"
        f"Columns: {', '.join(columns)}\n"
        f"Row count: {len(rows)}\n"
        f"Data (JSON, up to 50 rows):\n{json.dumps(sample, default=str)}"
    )
    try:
        out = llm.generate_json(_ANALYSIS_SYSTEM, user)
    except Exception:  # noqa: BLE001
        logger.warning("Analysis pass failed", exc_info=True)
        return None
    summary = str(out.get("summary") or "").strip()
    insights = [str(x).strip() for x in (out.get("insights") or []) if str(x).strip()][:5]
    trends = [str(x).strip() for x in (out.get("trends") or []) if str(x).strip()][:4]
    if not summary and not insights:
        return None
    return {"summary": summary, "insights": insights, "trends": trends}


def _sanitize_chart(
    chart: Any, columns: list[str], rows: list[dict]
) -> dict[str, Any] | None:
    """Validate the LLM's chart suggestion against the real result set.

    Returns a clean spec {type, x, series[], title, drilldown?} or None if the
    result isn't chartable (scalar, <2 rows, unknown columns, no numeric series).
    """
    if not isinstance(chart, dict) or len(rows) < 2:
        return None
    ctype = str(chart.get("type", "")).lower()
    if ctype not in ("bar", "line", "area", "pie"):
        return None
    colset = set(columns)
    x = chart.get("x")
    if x not in colset:
        return None
    series = [s for s in (chart.get("series") or []) if s in colset and s != x]
    if not series:
        # fall back to any numeric column that isn't x
        series = [
            c
            for c in columns
            if c != x and any(isinstance(r.get(c), (int, float)) for r in rows)
        ]
    if not series:
        return None
    spec = {
        "type": ctype,
        "x": x,
        "series": series[:6],  # soft cap per the categorical series ladder
        "title": str(chart.get("title") or "").strip(),
    }
    drill = chart.get("drilldown")
    if isinstance(drill, str) and drill.strip().lower() not in ("", "none", "null", "na", "n/a"):
        spec["drilldown"] = drill.strip()
    return spec


def _fmt_value(val) -> str:
    """1234567 → '1,234,567'; 2.8810077 → '2.88'; anything else as text."""
    if isinstance(val, bool) or val is None:
        return str(val)
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if num.is_integer() and abs(num) < 1e15:
        return f"{int(num):,}"
    return f"{num:,.2f}" if abs(num) >= 1 else f"{num:.3g}"


# "[SUM(t1.overall_count)]", "{total_abha}", "[value]", "<count>": a slot the model meant for the number.
_PLACEHOLDER_RE = re.compile(r"\[[^\[\]\n]{1,80}\]|\{[^{}\n]{1,80}\}|<[a-z_][\w ]{0,40}>", re.I)


def _format_answer(template: str, columns: list[str], rows: list[dict]) -> str:
    """Produce a concise plain-language answer.

    For a single scalar result we substitute the value inline; otherwise we
    summarise row/column counts and let the table carry the detail.
    """
    # Keep the answer in the LLM's language (English/Hindi/Hinglish); the table or
    # chart carries the row/column detail, so we don't append English summaries.
    template = (template or "").strip()
    if not rows:
        return template or "No matching records were found."
    if len(rows) == 1 and len(columns) == 1:
        # Readable label and number: "Percentage of total: 2.88", never
        # "percentage_of_total = 2.8810077932815625".
        val = rows[0][columns[0]]
        from app.graph.plain import column_words

        words = column_words(columns[0])
        label = words[:1].upper() + words[1:]
        shown = _fmt_value(val)
        base = template or f"{label}: {shown}"
        # The model sometimes leaves a placeholder for the number ("was [SUM(overall_count)]",
        # "{total}"): put the actual value there (display only — the value is from the rows).
        filled = _PLACEHOLDER_RE.sub(shown, base) if template else base
        if filled != base:
            return filled
        return base if (str(val) in base or shown in base) else f"{base} ({label}: {shown})"
    return template or f"{len(rows)} rows returned."

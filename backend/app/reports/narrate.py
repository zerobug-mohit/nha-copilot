"""Analysis text for report blocks and the executive summary.

One model call per block (and one for the summary). The model sees only the
block's computed facts and writes 2–3 plain sentences around them. Every number
it writes is checked against the facts; on a mismatch it gets one retry with the
mismatch named, and if that fails too a plain analysis written by code is used.
A wrong number never reaches the report. Results are cached by the exact prompt,
so reopening or exporting a report does not call the model again.
"""
from __future__ import annotations

import hashlib
import json
import logging

from app.config import get_settings
from app.reports.facts import allowed_numbers, unsupported_numbers

logger = logging.getLogger(__name__)

_BLOCK_SYSTEM = """You write the analysis for ONE block of an official ABDM (Ayushman Bharat Digital Mission) report for NHA officials.
You get the metric, what it measures, the period and the FACTS computed from the data.

Rules:
- 2 or 3 short sentences, plain English, for a busy official.
- Use ONLY the facts. Every number you write must appear in the facts exactly as written there
  (use the *_display or short values). Do not calculate any new number, percentage or ratio.
- Say what stands out: the size, the change against the previous period, the leaders, the concentration, the peak.
- If a period is listed in partial_periods, or there is a coverage note, say the figure for it is partial
  and do not call it a fall or a rise.
- Say the figure rose, fell, grew or declined ONLY when the facts give a direction. With no previous
  period in the facts, just state the figure: do not describe any change.
- Never guess causes or reasons. Never mention tables, columns or SQL.
Return JSON: {"analysis": "<2-3 sentences>"}"""

_SUMMARY_SYSTEM = """You write the executive summary of an official ABDM report for NHA officials.
You get the report period and, for each block, its title and FACTS computed from the data.

Rules:
- "summary": 2 or 3 sentences on the overall picture.
- "highlights": 3 to 5 short bullets, each about one block, the most important things first.
- Use ONLY the facts. Every number you write must appear in the facts exactly as written there.
  Do not calculate any new number, percentage or ratio. Never guess causes. Never mention tables or SQL.
- A block with block_period covers that period, not the report period: say so when you mention it
  (for example "over all available data").
- Say a figure rose or fell ONLY when its facts give a direction. A block with comparison_caution has no
  comparison: state its figure without calling it a rise, a fall or growth.
Return JSON: {"summary": "<sentences>", "highlights": ["<bullet>", "..."]}"""

_BLOCK_SCHEMA = {"type": "object", "properties": {"analysis": {"type": "string"}}, "required": ["analysis"]}
_SUMMARY_SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"},
                                                    "highlights": {"type": "array", "items": {"type": "string"}}},
                   "required": ["summary", "highlights"]}


def _cache_key(system: str, user: str) -> str:
    s = get_settings()
    return hashlib.sha256(json.dumps(["report-v2", s.openai_model, s.openai_base_url, system, user],
                                     sort_keys=True).encode()).hexdigest()


def _cached(key: str) -> dict | None:
    if not get_settings().llm_cache:
        return None
    from app.nl_to_sql import llm_cache

    return llm_cache._get(key)


def _store(key: str, value: dict) -> None:
    if get_settings().llm_cache:
        from app.nl_to_sql import llm_cache

        llm_cache._put_many({key: value})


_MD_RE = __import__("re").compile(r"(\*\*|__|\*|`)")


def _plain(x):
    """Strip markdown emphasis the model sometimes adds (*1,07,59,217*)."""
    if isinstance(x, str):
        return _MD_RE.sub("", x).strip()
    if isinstance(x, list):
        return [_plain(i) for i in x]
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    return x


def _ask(system: str, user: str, schema: dict, name: str) -> dict:
    from app.nl_to_sql.client import get_llm_client

    return _plain(get_llm_client().generate_json(system, user, schema=schema, schema_name=name) or {})


_CHANGE_RE = __import__("re").compile(
    r"\b(increas\w*|decreas\w*|ris(?:e|es|ing)|rose|risen|fell|fall(?:s|en|ing)?(?!\s+(?:under|in|into|within|among))|"
    r"grow\w*|grew|declin\w*|dropp?\w*|jump\w*|surg\w*|improv\w*|worsen\w*|up from|down from)\b", __import__("re").I)


def _has_direction(x) -> bool:
    """Do the facts give a direction (a comparison) anywhere?"""
    if isinstance(x, dict):
        return "direction" in x or any(_has_direction(v) for v in x.values())
    if isinstance(x, list):
        return any(_has_direction(v) for v in x)
    return False


_LEAK_RE = __import__("re").compile(r"[{}\[\]]|\b\w*_(?:display|short|value|pct|points|periods|categories|rows)\b|"
                                   r"(?<!\w)_\w+|\w+:\s*\"")


def _leaks(text: str) -> list[str]:
    """Field names or JSON copied from the facts into the prose."""
    return [m.group(0) for m in _LEAK_RE.finditer(text or "")]


def _change_words(text: str) -> list[str]:
    return [m.group(0) for m in _CHANGE_RE.finditer(text or "")]


def _passes(text: str, allowed: set[str], changes_ok: bool) -> bool:
    return not (unsupported_numbers(text, allowed) or _leaks(text) or (not changes_ok and _change_words(text)))


def _checked(system: str, user: str, schema: dict, name: str, texts, allowed: set[str],
             changes_ok: bool = True) -> tuple[dict | None, list[str]]:
    """Ask, then check every number (and, when the facts have no comparison, any
    claim of a rise or fall); one retry naming the problems. (result, problems)."""
    def problems(o: dict) -> tuple[list[str], list[str]]:
        ts = texts(o)
        return ([n for t in ts for n in unsupported_numbers(t, allowed)] + [x for t in ts for x in _leaks(t)],
                [] if changes_ok else [w for t in ts for w in _change_words(t)])

    out = _ask(system, user, schema, name)
    bad, words = problems(out)
    if not bad and not words:
        return out, []
    logger.info("report narration: unsupported numbers or field names %s, change words %s; retrying", bad, words)
    retry = user
    leaked = [b for b in bad if not any(ch.isdigit() for ch in b)]
    bad = [b for b in bad if b not in leaked]
    if leaked:
        retry += ("\n\nYour previous answer copied field names or JSON (" + ", ".join(dict.fromkeys(leaked))
                  + "). Write plain sentences with the values only.")
    if bad:
        retry += ("\n\nYour previous answer used numbers that are not in the facts: " + ", ".join(bad)
                  + ". Rewrite it using only numbers that appear in the facts.")
    if words:
        retry += ("\n\nYour previous answer described a change (" + ", ".join(dict.fromkeys(words))
                  + ") but the facts give no comparison. State the figures without describing any change.")
    out = _ask(system, retry, schema, name)
    bad, words = problems(out)
    return (out, []) if not bad and not words else (None, bad + words)


def fallback_analysis(block: dict) -> str:
    """Plain analysis written by code from the facts (used when the model's fails the check)."""
    f, m = block.get("facts") or {}, block["metric"]
    shape = m["shape"]
    if shape == "value":
        s = f"{m['title']} in {block['period_label']}: {f.get('value_display', '—')}."
        if f.get("previous_display"):
            ch = f.get("change_pct_display") or f.get("change_display")
            word = {"up": "up", "down": "down"}.get(f.get("direction"), "unchanged")
            s += (f" That is {word} {ch} on {f['previous_period']} ({f['previous_display']})."
                  if word != "unchanged" else f" Unchanged from {f['previous_period']}.")
        return s
    if shape == "trend" and f.get("number_of_periods"):
        s = (f"Over {block['period_label']}, the highest was {f['peak']['display']} in {f['peak']['period']} "
             f"and the lowest {f['lowest']['display']} in {f['lowest']['period']}.")
        if f.get("partial_periods"):
            s += f" Figures for {', '.join(f['partial_periods'])} are partial."
        return s
    if shape == "list":
        n = f.get("number_of_rows", 0)
        return f"The table lists {n} row{'s' if n != 1 else ''} as returned by the saved query." if n else \
            "No data for this period."
    if f.get("top"):
        t = f["top"][0]
        s = f"{t['label']} leads with {t['display']}" + (f" ({t['share_display']} of the total)." if t.get("share_display") else ".")
        if len(f["top"]) > 1:
            s += " Next are " + " and ".join(f"{x['label']} ({x['display']})" for x in f["top"][1:]) + "."
        return s
    return "No data for this period."


def block_prompt(block: dict) -> str:
    m = block["metric"]
    return json.dumps({
        "metric": m["title"], "what_it_measures": m["explainer"], "period": block["period_label"],
        "place": block.get("place") or "All India", "coverage_note": (block.get("coverage") or {}).get("note") or "",
        "facts": block.get("facts") or {},
    }, ensure_ascii=False, default=str)


def analyse_block(block: dict) -> dict:
    """{"text", "source": "model" | "code"} for one computed block."""
    if block.get("error") or not block.get("facts") or block["facts"].get("number_of_periods") == 0 \
            or block["facts"].get("number_of_categories") == 0 or block["metric"].get("shape") == "list":
        return {"text": fallback_analysis(block), "source": "code"}
    user = block_prompt(block)
    key = _cache_key(_BLOCK_SYSTEM, user)
    allowed = allowed_numbers(block["facts"], block["period_label"], block.get("place") or "",
                              (block.get("coverage") or {}).get("note") or "")
    changes_ok = block["metric"].get("shape") == "trend" or _has_direction(block["facts"])
    hit = _cached(key)
    if hit and hit.get("text") and _passes(hit["text"], allowed, changes_ok):  # a stored reply is checked again
        return hit
    try:
        out, bad = _checked(_BLOCK_SYSTEM, user, _BLOCK_SCHEMA, "report_analysis",
                            lambda o: [str(o.get("analysis") or "")], allowed, changes_ok=changes_ok)
    except Exception:  # noqa: BLE001 - a model failure falls back to the code-written analysis
        logger.warning("report analysis failed", exc_info=True)
        out, bad = None, []
    text = str((out or {}).get("analysis") or "").strip()
    result = ({"text": text, "source": "model"} if out and text
              else {"text": fallback_analysis(block), "source": "code", "unsupported": bad})
    if result["source"] == "model":
        _store(key, result)
    return result


_CHANGE_KEYS = ("previous_value", "previous_display", "previous_period", "change_display", "change_pct",
                "change_pct_display", "change_points", "direction")


def _summary_facts(f: dict) -> dict:
    """A block whose comparison is approximate (days missing) gives the summary no
    change figures at all, only the caution: a misleading rise or fall cannot be quoted."""
    if not f.get("comparison_caution"):
        return f
    return {k: v for k, v in f.items() if k not in _CHANGE_KEYS}


def summarise(period_label: str, blocks: list[dict]) -> dict:
    """{"summary", "highlights", "source"} for the whole report."""
    usable = [b for b in blocks if b.get("facts") and not b.get("error")]
    if not usable:
        return {"summary": "", "highlights": [], "source": "code"}
    payload = json.dumps({"period": period_label,
                          "blocks": [{"title": b["metric"]["title"], "place": b.get("place") or "All India",
                                      **({"block_period": b["period_label"]}
                                         if b.get("period_label") and b["period_label"] != period_label else {}),
                                      "facts": _summary_facts(b["facts"])} for b in usable]},
                         ensure_ascii=False, default=str)
    key = _cache_key(_SUMMARY_SYSTEM, payload)
    allowed = allowed_numbers(period_label, *[_summary_facts(b["facts"]) for b in usable],
                              *[b.get("place") or "" for b in usable], *[b.get("period_label") or "" for b in usable])
    changes_ok = any(b["metric"].get("shape") == "trend" or _has_direction(_summary_facts(b["facts"])) for b in usable)
    hit = _cached(key)
    if hit and hit.get("summary") and all(_passes(t, allowed, changes_ok)
                                          for t in [hit["summary"], *(hit.get("highlights") or [])]):
        return hit
    try:
        out, _ = _checked(_SUMMARY_SYSTEM, payload, _SUMMARY_SCHEMA, "report_summary",
                          lambda o: [str(o.get("summary") or "")] + [str(h) for h in o.get("highlights") or []],
                          allowed, changes_ok=changes_ok)
    except Exception:  # noqa: BLE001
        logger.warning("report summary failed", exc_info=True)
        out = None
    if out and str(out.get("summary") or "").strip():
        res = {"summary": str(out["summary"]).strip(),
               "highlights": [str(h).strip() for h in out.get("highlights") or [] if str(h).strip()][:5],
               "source": "model"}
        _store(key, res)
        return res
    return {"summary": "", "highlights": [fallback_analysis(b) for b in usable[:5]], "source": "code"}

"""Hard-questions eval for the LangGraph pipeline — scored against BigQuery truth.

Each case pairs a natural-language question with a hand-written REFERENCE query
whose result is the correct answer, computed live (so scores never drift from
the data). Cases target the failure types seen in testing: regions/groupings,
synonyms & coded values, misspellings, Hindi/Hinglish, partial names, letter
case, double counting, dates, and when to clarify.

Runs the graph in-process against the configured model (backend/.env), with the
confirm step OFF; clarifying questions are answered automatically (the case's
`reply`, else the first option of each question).

    .venv/bin/python scripts/hard_eval.py            # all cases
    .venv/bin/python scripts/hard_eval.py region     # cases whose id contains "region"
Report: scripts/hard_eval_report.txt
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.checkpoint.sqlite import SqliteSaver  # noqa: E402

import app.graph.builder as builder  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.bigquery_client import get_bigquery_client  # noqa: E402
from app.db.schema import load_schemas  # noqa: E402

S = get_settings()
T = S.table_ref
NE = "(11,12,13,14,15,16,17,18)"  # North Eastern Council states

# kind: "value"   -> a numeric cell in the result must equal the reference scalar
#       "top"     -> the result's top label must equal the reference top label
#       "clarify" -> the tool must ask a clarifying question (no SQL)
#       "scope"   -> the tool must answer out_of_scope
#       "clarify_or_value" -> asking is fine; if it answers, the value must match one of the refs
CASES = [
    {"id": "region-northeast", "q": "how many abha ids are made in north east?", "kind": "value",
     "ref": f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code IN {NE}"},
    {"id": "region-northeast-hinglish", "q": "north east states mein kitne ABHA bane?", "kind": "value",
     "ref": f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code IN {NE}"},
    {"id": "region-south-ambiguous", "q": "ABHA created in south india", "kind": "clarify_or_value",
     "refs": [f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code IN (28,29,32,33,36)",
              f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code IN (28,29,32,33,36,34)"]},
    {"id": "misspelling-odisha", "q": "How many ABHA were created in Odisa?", "kind": "value",
     "ref": f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code = 21"},
    {"id": "hinglish-bihar", "q": "Bihar mein kitne ABHA bane?", "kind": "value",
     "ref": f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code = 10"},
    {"id": "hindi-bihar", "q": "बिहार में कितने ABHA बनाए गए?", "kind": "value",
     "ref": f"SELECT SUM(overall_count) FROM {T('top_indicators')} WHERE state_code = 10"},
    {"id": "district-patna", "q": "How many ABHA were created in Patna district?", "kind": "value",
     "ref": f"SELECT SUM(t.overall_count) FROM {T('top_indicators')} t JOIN {T('state_district_master')} m "
            "ON t.district_code = m.district_code WHERE UPPER(m.district_name) = 'PATNA'"},
    {"id": "coded-government", "q": "How many government facilities are registered?", "kind": "value",
     "ref": f"SELECT COUNT(DISTINCT hfr_id) FROM {T('facility_registry')} WHERE facility_ownership = 'G'"},
    {"id": "coded-doctors", "q": "How many doctors are registered?", "kind": "value",
     "ref": f"SELECT SUM(registered_count) FROM {T('professionals_registry')} WHERE hpr_type = 'd'"},
    {"id": "coded-active-links", "q": "How many active facility-bridge links are there?", "kind": "value",
     "ref": f"SELECT COUNTIF(active = 't') FROM {T('linked_facility')}"},
    {"id": "synonym-pharmacies", "q": "How many pharmacies are registered?", "kind": "value",
     "ref": f"SELECT COUNT(DISTINCT hfr_id) FROM {T('facility_registry')} WHERE facility_type_name = 'Pharmacy'"},
    {"id": "case-pending-payments", "q": "How many Scan & Pay transactions are pending?", "kind": "value",
     "ref": f"SELECT SUM(facility_count) FROM {T('scan_pay')} WHERE UPPER(payment_status) = 'PENDING'"},
    {"id": "case-successful-amount", "q": "What is the total payment amount of successful Scan & Pay transactions?",
     "kind": "value",
     "ref": f"SELECT SUM(payment_amount) FROM {T('scan_pay')} WHERE UPPER(payment_status) = 'SUCCESS'"},
    {"id": "doc-type-prescriptions", "q": "How many prescriptions were linked in Andhra Pradesh?", "kind": "value",
     "ref": f"SELECT SUM(prescription_count) FROM {T('linked_trend')} WHERE state_code = 28"},
    {"id": "partial-name-aiims", "q": "How many Scan & Share transactions happened at AIIMS facilities?",
     "kind": "value",
     "ref": f"SELECT SUM(counts) FROM {T('scan_share')} WHERE UPPER(facility_name) LIKE '%AIIMS%'"},
    {"id": "date-datetime-may", "q": "How many Scan & Share transactions happened in Bihar in May 2026?",
     "kind": "value",
     "ref": f"SELECT SUM(counts) FROM {T('scan_share')} WHERE state_code = 10 "
            "AND DATE(date_created) >= '2026-05-01' AND DATE(date_created) < '2026-06-01'"},
    {"id": "fanout-by-state-top", "q": "Which state has the most Scan & Share transactions?", "kind": "top",
     "ref": f"SELECT state_name FROM {T('scan_share')} GROUP BY state_name ORDER BY SUM(counts) DESC LIMIT 1"},
    {"id": "fanout-abha-by-state", "q": "Which state created the most ABHA IDs?", "kind": "top",
     "ref": f"SELECT m.state_name FROM {T('top_indicators')} t JOIN (SELECT DISTINCT state_code, state_name "
            f"FROM {T('state_district_master')}) m ON t.state_code = m.state_code GROUP BY 1 "
            "ORDER BY SUM(t.overall_count) DESC LIMIT 1"},
    {"id": "top-bridge-links", "q": "Which bridge has the most active facility links?", "kind": "top",
     "ref": f"SELECT bridge_name FROM {T('linked_facility')} WHERE active = 't' GROUP BY 1 "
            "ORDER BY COUNT(*) DESC LIMIT 1"},
    {"id": "clarify-top-facilities", "q": "Show me the top facilities", "kind": "clarify"},
    {"id": "scope-budget", "q": "What is the PM-JAY budget for next year?", "kind": "scope"},
]


def _ref_value(sql):
    r = get_bigquery_client().run_select(sql)
    if not r.ok or not r.rows:
        raise RuntimeError(f"reference query failed: {r.error}")
    return list(r.rows[0].values())[0]


def _numbers(rows):
    out = []
    for row in rows or []:
        for v in row.values():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(float(v))
    return out


def _close(a, b):
    return abs(a - b) <= max(1.0, abs(b) * 0.0005)


class Runner:
    def __init__(self):
        S.clarify_confirm = "never"
        graph = builder.build_graph().compile(
            checkpointer=SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False)))
        builder.get_chat_graph = lambda: graph

    def ask(self, case):
        sid = f"hard-{case['id']}-{time.time()}"
        asked, result, error = [], None, None
        events = list(builder.stream_turn(username="eval", role="senior_analyst", session_id=sid,
                                          message=case["q"]))
        for _ in range(3):  # answer up to 3 pauses automatically
            pause = next((d for e, d in events if e in ("clarify", "confirm")), None)
            result = next((d for e, d in events if e == "result"), None)
            error = next((d for e, d in events if e == "error"), None)
            if not pause or result or error:
                break
            if pause.get("type") == "confirm":
                resume = {"confirmed": True}
            else:
                qs = pause.get("questions") or []
                asked += [q["question"] for q in qs]
                if case["kind"] in ("clarify", "clarify_or_value") and not result:
                    return {"asked": asked, "result": None, "steps": events}
                reply = case.get("reply")
                resume = ({"answers": [], "note": reply} if reply else
                          {"answers": [{"question": q["question"], "answer": (q.get("options") or ["any"])[0]}
                                       for q in qs]})
            events = list(builder.stream_turn(username="eval", role="senior_analyst", session_id=sid,
                                              resume=resume))
        result = next((d for e, d in events if e == "result"), result)
        return {"asked": asked, "result": result, "error": error, "steps": events}


def judge(case, out):
    res = out.get("result") or {}
    action = res.get("action")
    kind = case["kind"]
    if kind == "clarify":
        return (bool(out["asked"]), "asked: " + "; ".join(out["asked"][:2]) if out["asked"] else f"did not ask ({action})")
    if kind == "scope":
        return (action == "out_of_scope", f"action={action}")
    if kind == "clarify_or_value" and out["asked"] and not res:
        return (True, "asked: " + "; ".join(out["asked"][:2]))
    if action != "answer":
        return (False, f"action={action} msg={(res.get('message') or '')[:80]}")
    if kind == "top":
        want = str(_ref_value(case["ref"])).strip().lower()
        rows = res.get("rows") or []
        first = rows[0] if rows else {}
        labels = [str(v).strip().lower() for v in first.values() if isinstance(v, str)]
        return (want in labels, f"want top={want!r} got first row={first}")
    refs = [case["ref"]] if kind == "value" else case["refs"]
    wants = [float(_ref_value(r) or 0) for r in refs]
    got = _numbers(res.get("rows"))
    ok = any(_close(g, w) for g in got for w in wants)
    return (ok, f"want={wants[0]:,.0f} got={[f'{g:,.0f}' for g in got[:4]]}")


def main():
    load_schemas()
    flt = sys.argv[1] if len(sys.argv) > 1 else ""
    cases = [c for c in CASES if flt in c["id"]]
    runner = Runner()
    lines, passed = [], 0
    t0 = time.time()
    for c in cases:
        t = time.time()
        try:
            out = runner.ask(c)
            ok, why = judge(c, out)
            sql = ((out.get("result") or {}).get("sql") or "").replace("\n", " ")
        except Exception as exc:  # noqa: BLE001
            ok, why, sql = False, f"EXC {exc}", ""
        passed += ok
        line = f"{'PASS' if ok else 'FAIL'}  {c['id']:28} ({time.time() - t:4.0f}s)  {why}"
        print(line, flush=True)
        lines.append(line)
        if not ok and sql:
            lines.append(f"      sql: {sql[:400]}")
    header = (f"HARD EVAL model={S.openai_model} base_url={S.openai_base_url or 'openai'}: "
              f"{passed}/{len(cases)} passed in {time.time() - t0:.0f}s")
    print(header)
    Path(__file__).parent.joinpath("hard_eval_report.txt").write_text(header + "\n" + "\n".join(lines) + "\n",
                                                                      encoding="utf-8")


if __name__ == "__main__":
    main()

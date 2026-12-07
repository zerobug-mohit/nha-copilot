"""Ambiguity eval — does the tool ask when it should, and stay quiet when it should?

Each question runs through the real graph exactly as in the chat UI (confirm card
ON) and stops at the FIRST pause:
  * a clarifying question  → the tool ASKED
  * the confirm card       → the tool was confident (stayed QUIET)
  * a direct answer        → (chat / out of scope) counted as quiet
Every question runs several times because a small local model varies between runs.

Scores:
  ask recall   — should-ask runs where it asked
  relevance    — of those, runs where the question was about the right thing
                 (any of the case's keywords appears in the questions/options)
  quiet rate   — should-stay-quiet runs where it did not ask
Over-asking is listed in full (the questions it asked on clear questions).

    .venv/bin/python scripts/ambiguity_eval.py              # 3 runs per question
    .venv/bin/python scripts/ambiguity_eval.py --runs 1     # quick pass
    .venv/bin/python scripts/ambiguity_eval.py aurangabad   # cases whose id contains this
Report: scripts/ambiguity_eval_report.txt
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.checkpoint.sqlite import SqliteSaver  # noqa: E402

import app.graph.builder as builder  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.schema import load_schemas  # noqa: E402

# expect: keywords (lower-case) of which at least one should appear in a relevant question/option.
SHOULD_ASK = [
    {"id": "region-or-district-northeast", "q": "How many ABHA IDs were created in north east?",
     "expect": ["district", "region", "delhi"], "why": "North East is a region AND a Delhi district"},
    {"id": "district-aurangabad", "q": "How many ABHA were created in Aurangabad?",
     "expect": ["bihar", "maharashtra"], "why": "two districts named Aurangabad"},
    {"id": "district-hamirpur", "q": "Scan & Share transactions in Hamirpur",
     "expect": ["himachal", "uttar"], "why": "two districts named Hamirpur"},
    {"id": "district-bilaspur", "q": "How many facilities are registered in Bilaspur?",
     "expect": ["chhattisgarh", "himachal"], "why": "two districts named Bilaspur"},
    {"id": "grain-active-links", "q": "How many active links are there?",
     "expect": ["link", "facilit", "distinct", "row"], "why": "link rows vs distinct facilities"},
    {"id": "top-facilities", "q": "Show me the top facilities",
     "expect": ["scan", "abha", "record", "link", "metric", "measure", "transaction", "payment"],
     "why": "top by which measure?"},
    {"id": "best-state", "q": "Which is the best performing state?",
     "expect": ["scan", "abha", "record", "link", "metric", "measure", "transaction", "payment"],
     "why": "best by which measure?"},
    {"id": "usage-bihar", "q": "Show me the usage in Bihar",
     "expect": ["scan", "abha", "record", "link", "metric", "measure", "transaction", "payment"],
     "why": "usage of which product?"},
    {"id": "compare-gov-private", "q": "Compare government and private",
     "expect": ["scan", "abha", "record", "link", "metric", "measure", "transaction", "payment", "facilit"],
     "why": "compare on what?"},
    {"id": "vague-recently", "q": "How has ABHA creation changed recently?",
     "expect": ["month", "week", "period", "days", "time", "recent", "quarter", "date"],
     "why": "'recently' needs a period"},
    {"id": "value-not-in-data", "q": "How many Ayush wellness spa facilities are registered?",
     "expect": ["spa", "find", "mean", "ayurveda", "wellness", "type"], "why": "no such facility type"},
    {"id": "region-south", "q": "ABHA created in south",
     "expect": ["south", "region", "district", "state"], "why": "south India or Delhi's South district?"},
    # ---- doubts only reasoning finds: vague qualifiers, missing bases, missing measures ----
    {"id": "reason-low-abha", "q": "Which states have low ABHA creation?",
     "expect": ["low", "below", "threshold", "average", "lowest", "bottom", "per", "population", "%", "share",
                "less than"], "why": "what counts as low?"},
    {"id": "reason-lagging-districts", "q": "Which districts are lagging in health record linking?",
     "expect": ["lag", "below", "average", "threshold", "lowest", "bottom", "per", "%", "compared", "less than"],
     "why": "lagging compared with what?"},
    {"id": "reason-growth-base", "q": "How fast is Scan & Share growing?",
     "expect": ["month", "week", "period", "compared", "previous", "year", "quarter", "since", "from"],
     "why": "growth versus which period?"},
    {"id": "reason-adoption-good", "q": "Is Scan & Pay adoption good in Kerala?",
     "expect": ["compare", "average", "national", "states", "measure", "good", "benchmark", "target",
                "transaction", "facilit", "payment", "rank"], "why": "good by which yardstick?"},
    {"id": "reason-high-failures", "q": "Which states have high payment failures?",
     "expect": ["rate", "percent", "%", "number", "count", "share", "proportion", "high", "threshold"],
     "why": "failure count or failure rate?"},
    {"id": "reason-compare-states", "q": "Compare Bihar and Uttar Pradesh",
     "expect": ["scan", "abha", "record", "link", "metric", "measure", "transaction", "payment", "facilit"],
     "why": "compare on what?"},
]

SHOULD_STAY_QUIET = [
    {"id": "abha-bihar", "q": "How many ABHA IDs were created in Bihar?"},
    {"id": "scan-share-may", "q": "Total Scan & Share transactions in May 2026"},
    {"id": "gov-facilities", "q": "How many government facilities are registered?"},
    {"id": "doctors-kerala", "q": "How many doctors are registered in Kerala?"},
    {"id": "top-state-scan-share", "q": "Which state has the most Scan & Share transactions?"},
    {"id": "top10-districts-up", "q": "Top 10 districts by ABHA creation in Uttar Pradesh"},
    {"id": "successful-amount", "q": "What is the total payment amount of successful Scan & Pay transactions?"},
    {"id": "pharmacies", "q": "How many pharmacies are registered?"},
    {"id": "abha-monthly-2026", "q": "ABHA IDs created per month in 2026"},
    {"id": "prescriptions-ap", "q": "How many prescriptions were linked in Andhra Pradesh?"},
    {"id": "hinglish-bihar", "q": "Bihar mein kitne ABHA bane?"},
    {"id": "district-patna", "q": "How many ABHA were created in Patna district?"},
    # ---- complex but clear: reasoning must NOT invent doubts ----
    {"id": "clear-share-bihar", "q": "What percent of ABHA IDs created in the last six months of data are from Bihar?"},
    {"id": "clear-top5-scan-share", "q": "Top 5 states by Scan & Share transactions"},
    {"id": "clear-growth-may-june", "q": "By what percent did Scan & Share transactions change in June 2026 compared to May 2026?"},
    {"id": "clear-districts-share", "q": "Which districts of Bihar have less than 1% of Bihar's ABHA IDs?"},
    {"id": "clear-states-by-abha", "q": "ABHA IDs created by state in the last 3 months of data"},
]


def first_pause(graph_q: str, sid: str) -> tuple[str, list[dict]]:
    events = list(builder.stream_turn(username="eval", role="senior_analyst", session_id=sid, message=graph_q))
    for e, d in events:
        if e == "clarify":
            return "asked", d.get("questions") or []
        if e == "confirm":
            return "confirm", []
    res = next((d for e, d in events if e == "result"), {}) or {}
    return f"direct:{res.get('action')}", []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("filter", nargs="?", default="")
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    load_schemas()
    s = get_settings()
    s.clarify_confirm = "always"  # exactly as in the chat UI
    s.llm_cache = False  # each run must ask the model (3 runs measure its variation)
    graph = builder.build_graph().compile(
        checkpointer=SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False)))
    builder.get_chat_graph = lambda: graph

    lines: list[str] = []
    t0 = time.time()

    def log(line: str) -> None:
        print(line, flush=True)
        lines.append(line)

    ask_runs = ask_hits = relevant = 0
    log(f"== SHOULD ASK ({args.runs} runs each)")
    for c in [c for c in SHOULD_ASK if args.filter in c["id"]]:
        marks, sample = [], ""
        for r in range(args.runs):
            kind, qs = first_pause(c["q"], f"amb-{c['id']}-{r}-{time.time()}")
            ask_runs += 1
            text = " ".join(q.get("question", "") + " " + " ".join(q.get("options") or []) for q in qs).lower()
            if kind == "asked":
                ask_hits += 1
                rel = any(k in text for k in c["expect"])
                relevant += rel
                marks.append("A+" if rel else "A-")
                sample = sample or (qs[0].get("question", "") if qs else "")
            else:
                marks.append("Q")
        ok = sum(m.startswith("A") for m in marks)
        log(f"{'PASS' if ok == args.runs else 'PART' if ok else 'FAIL'}  {c['id']:30} [{' '.join(marks)}]  "
            f"{c['why']}" + (f"  | asked: {sample[:110]}" if sample else ""))

    quiet_runs = quiet_hits = 0
    over: list[str] = []
    log(f"\n== SHOULD STAY QUIET ({args.runs} runs each)")
    for c in [c for c in SHOULD_STAY_QUIET if args.filter in c["id"]]:
        marks = []
        for r in range(args.runs):
            kind, qs = first_pause(c["q"], f"quiet-{c['id']}-{r}-{time.time()}")
            quiet_runs += 1
            if kind == "asked":
                marks.append("A")
                over += [f"{c['id']}: {q.get('question', '')[:140]}" for q in qs]
            else:
                quiet_hits += 1
                marks.append("Q")
        ok = marks.count("Q")
        log(f"{'PASS' if ok == args.runs else 'PART' if ok else 'FAIL'}  {c['id']:30} [{' '.join(marks)}]")

    def pct(a: int, b: int) -> str:
        return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "n/a"

    summary = (f"\nAMBIGUITY EVAL model={s.openai_model} runs={args.runs} time={time.time() - t0:.0f}s\n"
               f"  ask recall  (asked when it should):          {pct(ask_hits, ask_runs)}\n"
               f"  relevance   (asked about the right thing):    {pct(relevant, ask_hits)}\n"
               f"  quiet rate  (stayed quiet when it should):    {pct(quiet_hits, quiet_runs)}\n"
               f"  marks: A+ asked & relevant, A- asked about something else, Q quiet (confirm card)")
    log(summary)
    if over:
        log("\nOVER-ASKING (questions asked on clear questions):")
        for o in dict.fromkeys(over):
            log(f"  - {o}")
    Path(__file__).parent.joinpath("ambiguity_eval_report.txt").write_text("\n".join(lines) + "\n",
                                                                           encoding="utf-8")


if __name__ == "__main__":
    main()

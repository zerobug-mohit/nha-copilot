"""Report Builder (app/reports): catalogue SQL, facts, the number check, narration, exports."""
from __future__ import annotations

from datetime import date

import pytest

from app.reports import facts as F
from app.reports import narrate as N
from app.reports.catalogue import BY_ID, FIXED_REPORT, METRICS, Params
from app.sql_safety.rbac_filter import check_rbac
from app.sql_safety.validator import validate_sql


# ---- catalogue: every metric's SQL passes the guardrails at its own role ----------------
@pytest.mark.parametrize("m", METRICS, ids=lambda m: m.id)
@pytest.mark.parametrize("state", [None, 10])
def test_catalogue_sql_passes_guardrails(m, state):
    sql = m.sql(Params(date(2026, 4, 1), date(2026, 7, 1), state if m.state_col else None, "month"))
    assert validate_sql(sql).ok, sql
    assert check_rbac(sql, m.min_role).allowed, sql
    assert "SELECT *" not in sql.upper()


def test_district_and_facility_metrics_need_higher_roles():
    assert not check_rbac(BY_ID["abha_by_district"].sql(Params(date(2026, 4, 1), date(2026, 7, 1), 10)), "viewer").allowed
    assert not check_rbac(BY_ID["scan_share_top_facilities"].sql(Params(date(2026, 4, 1), date(2026, 7, 1))),
                          "analyst").allowed


def test_state_breakdowns_keep_unmapped_rows():
    sql = BY_ID["abha_by_state"].sql(Params(date(2026, 4, 1), date(2026, 7, 1)))
    assert "LEFT JOIN" in sql and "State code" in sql  # totals always add up


def test_fixed_report_uses_known_metrics():
    assert all(m in BY_ID and c in BY_ID[m].charts for m, c in FIXED_REPORT)


# ---- facts ------------------------------------------------------------------------------
def test_indian_formatting():
    assert F.indian(29130393) == "2,91,30,393" and F.indian(999) == "999" and F.indian(1000) == "1,000"
    assert F.short(29130393) == "2.9 crore" and F.short(9378244) == "93.8 lakh"
    assert F.display(81.234, "percent") == "81.2%" and F.display(2152838, "rupees") == "₹21,52,838"


def test_previous_period():
    assert F.previous_period(date(2026, 6, 1), date(2026, 7, 1)) == (date(2026, 5, 1), date(2026, 6, 1))
    assert F.previous_period(date(2026, 4, 1), date(2026, 7, 1)) == (date(2026, 1, 1), date(2026, 4, 1))
    assert F.previous_period(date(2026, 6, 29), date(2026, 7, 6)) == (date(2026, 6, 22), date(2026, 6, 29))


def test_value_facts_change():
    m = BY_ID["abha_created"]
    f = F.value_facts(m, 29130393, 22513930, "June 2026", "May 2026")
    assert f["direction"] == "up" and f["change_pct_display"] == "29.4%" and f["previous_display"] == "2,25,13,930"
    r = F.value_facts(BY_ID["scan_pay_success_rate"], 81.2, 82.7, "June 2026", "May 2026")
    assert r["change_display"] == "1.5 percentage points" and r["direction"] == "down"


def test_breakdown_shares_only_for_complete_lists():
    rows = [{"state": "A", "value": 60}, {"state": "B", "value": 30}, {"state": "C", "value": 10}]
    f = F.breakdown_facts(BY_ID["abha_by_state"], rows, "state")
    assert f["top"][0]["share_display"] == "60.0%" and f["number_of_categories"] == 3
    cut = F.breakdown_facts(BY_ID["links_by_bridge"], [{"bridge": "x", "value": 5}], "bridge")
    assert "share_display" not in cut["top"][0] and "Top 10" in cut["note"]


def test_trend_partial_periods_excluded_from_peak():
    m = BY_ID["abha_trend"]
    rows = [{"period": "Week of 30 Mar 2026", "value": 1}, {"period": "Week of 06 Apr 2026", "value": 50},
            {"period": "Week of 13 Apr 2026", "value": 40}]
    f = F.trend_facts(m, rows, date(2026, 4, 1), date(2026, 4, 20), "week",
                      {"data_from": "2026-01-01", "data_to": "2026-07-10"})
    assert "Week of 30 Mar 2026" in f["partial_periods"]
    assert f["lowest"]["period"] == "Week of 13 Apr 2026"  # the partial first week is not "lowest"


def test_coverage_with_profile():
    from app.semantic import profile
    profile.set_profile({"tables": {"scan_share": {"dates": {"date_created": ["2026-04-01", "2026-07-10"]}}}})
    try:
        m = BY_ID["scan_share_txns"]
        assert F.coverage(m, date(2026, 5, 1), date(2026, 6, 1))["status"] == "full"
        assert F.coverage(m, date(2026, 3, 1), date(2026, 5, 1))["status"] == "partial"
        assert F.coverage(m, date(2026, 1, 1), date(2026, 2, 1))["status"] == "none"
        assert F.coverage(BY_ID["active_links"], date(2026, 1, 1), date(2026, 2, 1))["status"] == "current"
    finally:
        profile.set_profile(None)


# ---- the number check ---------------------------------------------------------------------
def test_number_check():
    facts = {"value_display": "2,91,30,393", "value_short": "2.9 crore", "change_pct_display": "29.4%",
             "previous_period": "May 2026"}
    ok = N.allowed_numbers(facts, "June 2026") if hasattr(N, "allowed_numbers") else F.allowed_numbers(facts, "June 2026")
    assert F.unsupported_numbers("2,91,30,393 IDs in June 2026, up 29.4% (2.9 crore), top 3", ok) == []
    assert F.unsupported_numbers("up 31% to 2,91,30,393", ok) == ["31%"] or F.unsupported_numbers(
        "up 31% to 2,91,30,393", ok) == ["31"]


class _LLM:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0

    def generate_json(self, *a, **k):
        self.calls += 1
        return self.replies.pop(0) if self.replies else {}


def _block():
    m = BY_ID["abha_created"]
    from app.reports.compute import metric_meta
    return {"metric": metric_meta(m), "period_label": "June 2026", "place": None, "coverage": {"status": "full"},
            "facts": F.value_facts(m, 29130393, 22513930, "June 2026", "May 2026")}


def test_narration_retries_then_falls_back(monkeypatch):
    import app.nl_to_sql.client as C
    llm = _LLM([{"analysis": "Up 35% to 2,91,30,393."}, {"analysis": "Up 36%."}])
    monkeypatch.setattr(C, "get_llm_client", lambda: llm)
    out = N.analyse_block(_block())
    assert llm.calls == 2 and out["source"] == "code" and "29.4%" in out["text"]


def test_narration_accepts_supported_numbers(monkeypatch):
    import app.nl_to_sql.client as C
    llm = _LLM([{"analysis": "In June 2026, *2,91,30,393* ABHA IDs were created, up 29.4% on May 2026."}])
    monkeypatch.setattr(C, "get_llm_client", lambda: llm)
    out = N.analyse_block(_block())
    assert out["source"] == "model" and "*" not in out["text"] and llm.calls == 1


def test_summary_withholds_approximate_changes():
    f = {"value_display": "1,07,59,217", "change_pct_display": "33.0%", "direction": "up",
         "comparison_caution": "Approximate comparison: May 2026 has data for 24 of its 31 days."}
    out = N._summary_facts(f)
    assert "change_pct_display" not in out and "direction" not in out and out["comparison_caution"]


# ---- exports open and contain every block ---------------------------------------------------
def _report():
    from app.reports.compute import metric_meta
    trend = {"metric": metric_meta(BY_ID["abha_trend"]), "period_label": "June 2026", "place": None,
             "coverage": {"status": "full", "note": ""}, "columns": ["period", "value"],
             "rows": [{"period": "01 Jun 2026", "value": 100}, {"period": "02 Jun 2026", "value": 150}],
             "facts": {"number_of_periods": 2}}
    mix = {"metric": metric_meta(BY_ID["facilities_by_ownership"]), "period_label": "June 2026", "place": "Bihar",
           "coverage": {"status": "full"}, "columns": ["ownership", "value"],
           "rows": [{"ownership": "Private", "value": 1753}, {"ownership": "Government", "value": 156}],
           "facts": {"number_of_categories": 2}}
    return {"title": "Test Report", "subtitle": "June 2026 · All India", "generated": "today",
            "summary": {"summary": "All good.", "highlights": ["One."]},
            "blocks": [{"block": _block() | {"rows": [{"value": 1}], "columns": ["value"]}, "chart": "tile",
                        "analysis": {"text": "Analysis text."}},
                       {"block": trend, "chart": "line", "analysis": {"text": "Trend text."}},
                       {"block": mix, "chart": "pie", "analysis": {"text": "Mix text."}}]}


def test_pdf_export():
    from app.reports.export import to_pdf
    pdf = to_pdf(_report())
    assert pdf[:4] == b"%PDF" and len(pdf) > 10_000


def test_docx_export():
    import io
    from docx import Document
    from app.reports.export import to_docx
    data = to_docx(_report())
    assert data[:2] == b"PK"
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    for s in ("Test Report", "Executive summary", "1. ABHA IDs created", "2. ABHA creation trend",
              "3. Facilities by ownership", "Analysis text.", "2,91,30,393"):
        assert s in text, s


def test_daily_trend_has_no_first_to_last_change():
    m = BY_ID["abha_trend"]
    rows = [{"period": f"0{i} Jun 2026", "value": v} for i, v in enumerate([10, 20, 5], 1)]
    f = F.trend_facts(m, rows, date(2026, 6, 1), date(2026, 6, 4), "day", {"data_from": "2026-01-01", "data_to": "2026-07-10"})
    assert "change_first_to_last_full" not in f

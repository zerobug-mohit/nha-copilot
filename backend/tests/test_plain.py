"""User-facing text never shows table names, column names or SQL fragments."""
from __future__ import annotations

import pytest

from app.graph import plain as plain_mod
from app.graph.plain import column_words, plain, plain_result


@pytest.fixture(autouse=True)
def vocab(monkeypatch):
    tables = {"top_indicators": "ABHA ID creation data", "healthid_top_indicators": "ABHA ID creation data",
              "linked_trend": "health-record linking data", "scan_share": "Scan & Share data",
              "scan_and_share": "Scan & Share data", "state_district_master": "state and district list"}
    cols = {c: column_words(c) for c in
            ("state_code", "state_name", "overall_count", "hfr_id", "facility_type", "status", "counts")}
    monkeypatch.setattr(plain_mod, "_vocab", lambda: (tables, cols))


def test_table_names_become_plain_descriptions():
    assert plain("aggregates data from the 'healthid_top_indicators' table") == \
        "aggregates data from the ABHA ID creation data"
    assert plain("`proj.ds.scan_and_share`") == "Scan & Share data"
    assert plain("top_indicators data runs from 2025") == "ABHA ID creation data runs from 2025"


def test_filters_read_as_words_and_sql_parentheticals_go():
    assert plain("“pharmacies” → facility_type = 'Pharmacy'") == "“pharmacies” → facility type: Pharmacy"
    assert plain("“pending” → status IN ('PENDING', 'FAIL')") == "“pending” → status: PENDING, FAIL"
    assert plain("Take ABHA IDs for Bihar (state_code = 10).") == "Take ABHA IDs for Bihar."


def test_column_names_become_words_but_ordinary_words_stay():
    assert plain("Sum overall_count per state_code") == "Sum ABHA IDs created per state"
    assert plain("Only 42% of the hfr_id values") == "Only 42% of the facility ID values"
    assert plain("The status of payments and the counts") == "The status of payments and the counts"


def test_result_keeps_sql_and_data_untouched():
    res = plain_result({"answer": "From the top_indicators table.", "sql": "SELECT overall_count FROM top_indicators",
                        "columns": ["overall_count"], "rows": [{"overall_count": 5}],
                        "analysis": {"summary": "overall_count is 5", "insights": ["state_code 10 leads"]}})
    assert res["answer"] == "From the ABHA ID creation data."
    assert res["sql"] == "SELECT overall_count FROM top_indicators" and res["columns"] == ["overall_count"]
    assert res["analysis"]["summary"] == "ABHA IDs created is 5"
    assert res["analysis"]["insights"] == ["state 10 leads"]

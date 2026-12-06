"""The repair loop remembers rejected queries; failures are explained honestly."""
from __future__ import annotations

from app.graph.nodes import _error_tag, _failure_message, _repair_block

FANOUT = "DOUBLE COUNTING: state_district_master has 780 rows but only 36 distinct (state_code) ..."
BQ = "400 POST https://bigquery.googleapis.com/...: Table \"dr\" must be qualified with a dataset"


def test_error_tags():
    assert _error_tag(FANOUT) == "DOUBLE COUNTING"
    assert _error_tag(BQ) == "BIGQUERY"


def test_every_rejected_query_is_shown_and_a_repeat_asks_for_a_fresh_query():
    first = _repair_block([{"sql": "SELECT 1", "error": FANOUT}])
    assert "SELECT 1" in first and "from scratch" not in first
    again = _repair_block([{"sql": "SELECT 1", "error": FANOUT}, {"sql": "SELECT 2", "error": BQ},
                           {"sql": "SELECT 3", "error": FANOUT}])
    assert all(q in again for q in ("SELECT 1", "SELECT 2", "SELECT 3"))
    assert "from scratch" in again and "QUERY PATTERN" in again


def test_failure_message_says_what_went_wrong():
    msg = _failure_message({"sql_error": FANOUT, "error_kind": "repairable"})
    assert "counted some rows more than once" in msg and "smaller steps" in msg
    assert "database rejected" in _failure_message({"sql_error": BQ, "error_kind": "repairable"})


def test_with_chain_without_final_select_is_detected():
    from app.graph.nodes import _missing_final_select
    assert _missing_final_select("WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a WHERE x = ')')")
    assert not _missing_final_select("WITH a AS (SELECT 1 AS x) SELECT x FROM a")
    assert not _missing_final_select("SELECT (1)")

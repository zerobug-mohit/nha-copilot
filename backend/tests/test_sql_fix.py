"""Code repairs for mechanical SQL mistakes (offline: fake profile and database)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.graph import sql_fix, sql_verify
from app.semantic import profile as P

PROFILE = {"tables": {
    "top_indicators": {"columns": {"state_code": "INT64", "overall_count": "INT64", "created_date": "DATE"}},
    "state_district_master": {"columns": {"state_code": "INT64", "district_code": "INT64",
                                          "state_name": "STRING", "district_name": "STRING",
                                          "population": "INT64"}},
}}


class FakeBQ:
    """Answers the uniqueness and 'determined by' probes."""

    def __init__(self, determined=True):
        self.determined = determined

    def run_select(self, sql, max_rows=None):
        if "COUNT(DISTINCT CONCAT" in sql and "GROUP BY" in sql:  # determined-by probe
            return SimpleNamespace(ok=True, rows=[{"bad": 0 if self.determined else 5}])
        return SimpleNamespace(ok=True, rows=[{"n": 780, "d": 36}])  # 780 districts, 36 states


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setattr(P, "get_profile", lambda *a, **k: PROFILE)
    monkeypatch.setattr(sql_verify, "_key_by_table",
                        lambda: {"top_indicators": "top_indicators", "state_district_master": "state_district_master"})
    monkeypatch.setattr(sql_fix, "get_settings",
                        lambda: SimpleNamespace(table_ref=lambda k: f"`p.d.{k}`"))
    monkeypatch.setattr(sql_verify, "get_settings",
                        lambda: SimpleNamespace(table_ref=lambda k: f"`p.d.{k}`"))
    sql_verify._unique_cache.clear()
    sql_fix._fd_cache.clear()


FANOUT = ("SELECT m.state_name, SUM(t.overall_count) AS v FROM top_indicators AS t "
          "JOIN state_district_master AS m ON t.state_code = m.state_code GROUP BY m.state_name")


def test_lookup_joined_on_part_of_its_key_becomes_one_row_per_key():
    fixed, notes = sql_fix.autofix(FANOUT, FakeBQ())
    flat = " ".join(fixed.split())
    assert notes and "SELECT DISTINCT state_code, state_name FROM `p.d.state_district_master`" in flat
    assert "AS m" in fixed


def test_lookup_as_the_from_table_is_also_deduplicated():
    """FROM master AS t1 JOIN per_state ON …: the master is the FROM table, not the joined one."""
    sql = ("WITH s AS (SELECT state_code, SUM(overall_count) AS v FROM top_indicators GROUP BY state_code) "
           "SELECT t1.state_name, s.v FROM state_district_master AS t1 JOIN s ON t1.state_code = s.state_code "
           "WHERE s.v > 10")
    fixed, notes = sql_fix.autofix(sql, FakeBQ())
    flat = " ".join(fixed.split())
    assert notes and "FROM ( SELECT DISTINCT state_code, state_name FROM `p.d.state_district_master` ) AS t1" in flat


def test_no_rewrite_when_used_columns_vary_within_the_key():
    sql = FANOUT.replace("m.state_name", "m.population")
    fixed, notes = sql_fix.autofix(sql, FakeBQ(determined=False))
    assert (fixed, notes) == (sql, [])


def test_cte_alias_used_as_a_table_is_renamed():
    sql = ("WITH date_range AS (SELECT DATE '2026-01-01' AS s) "
           "SELECT COUNT(*) FROM top_indicators AS t CROSS JOIN date_range AS dr "
           "WHERE t.created_date >= (SELECT s FROM dr)")
    fixed, notes = sql_fix.cte_alias_refs(sql)
    assert notes == ["dr → date_range"] and "FROM date_range" in fixed.replace("\n", " ")


def test_unasked_limit_is_raised_but_top_n_is_kept():
    sql = "SELECT state_code, SUM(overall_count) AS v FROM top_indicators GROUP BY state_code ORDER BY v LIMIT 15"
    fixed, notes = sql_fix.raise_unasked_limit(sql, None, "which states have less than 20% of ABHA IDs")
    assert "LIMIT 500" in fixed and notes
    assert sql_fix.raise_unasked_limit(sql, None, "top 15 states by ABHA IDs") == (sql, [])
    assert sql_fix.raise_unasked_limit(sql, None, "states with the lowest ABHA creation") == (sql, [])


class ProbeBQ(FakeBQ):
    def __init__(self, bad):
        super().__init__()
        self.bad = bad

    def run_select(self, sql, max_rows=None):
        if "d__" in sql:
            return SimpleNamespace(ok=True, rows=[{"bad": self.bad}])
        return super().run_select(sql)


MISSING = ("WITH d AS (SELECT t.district_code, SUM(t.overall_count) AS v FROM top_indicators AS t "
           "WHERE t.state_code = 10 GROUP BY 1) "
           "SELECT m.district_name, d.v FROM d JOIN state_district_master AS m "
           "ON d.district_code = m.district_code AND d.state_code = m.state_code")
ERR = "400 Name state_code not found inside d at [1:200]"


def test_missing_cte_column_is_added_when_proven_safe():
    fixed, notes = sql_fix.fix_from_error(MISSING, ERR, ProbeBQ(bad=0))
    flat = " ".join(fixed.split())
    assert notes == ["added state_code to d"] and "t.state_code FROM" in flat and "GROUP BY 1, t.state_code" in flat


def test_missing_cte_column_left_alone_when_it_would_split_groups():
    assert sql_fix.fix_from_error(MISSING, ERR, ProbeBQ(bad=3)) == (MISSING, [])


def test_window_condition_in_where_moves_to_qualify():
    sql = ("SELECT state_code, 100.0 * v / SUM(v) OVER () AS pct FROM per "
           "WHERE v > 0 AND 100.0 * v / SUM(v) OVER () < 20")
    fixed, notes = sql_fix.fix_from_error(sql, "400 Analytic function not allowed in WHERE clause at [1:5]", None)
    flat = " ".join(fixed.split())
    assert notes and "WHERE v > 0 QUALIFY 100.0 * v / SUM(v) OVER () < 20" in flat
    only = "SELECT state_code FROM per WHERE 100.0 * v / SUM(v) OVER () < 20"
    flat = " ".join(sql_fix.fix_from_error(only, "Analytic function not allowed in WHERE", None)[0].split())
    assert "WHERE TRUE QUALIFY" in flat
    assert sql_fix.fix_from_error(only, "some other error", None) == (only, [])

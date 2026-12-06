"""Data-aware SQL verification + uncertain-place detection — offline."""
from __future__ import annotations

import pytest

from app.db.bigquery_client import QueryResult
from app.graph import sql_verify as V
from app.nl_to_sql.pipeline import resolve_entities
from app.semantic import profile as P

PROFILE = {"built_at": 0, "tables": {
    "scan_pay": {"rows": 10, "columns": {}, "dates": {"date_created": ["2024-07-26", "2026-07-10"]}, "text": {
        "payment_status": {"distinct": 3, "values": {"SUCCESS": 5, "Pending": 3, "PENDING": 2}}}},
    "facility_registry": {"rows": 10, "columns": {}, "dates": {}, "text": {
        "facility_type_name": {"distinct": 2, "values": {"Pharmacy": 6, "Hospital": 4}},
        "facility_name": {"distinct": 9000, "values": None}}},
    "top_indicators": {"rows": 10, "columns": {}, "dates": {"created_date": ["2026-01-01", "2026-07-10"]},
                       "text": {}},
    "state_district_master": {"rows": 783, "columns": {}, "dates": {}, "text": {
        "state_name": {"distinct": 2, "values": {"Bihar": 38, "Assam": 35}},
        "district_name": {"distinct": 779, "values": None}}},
}}
SP = "`p.d.scan_pay_count`"
FR = "`p.d.health_facility_registry`"
TI = "`p.d.healthid_top_indicators`"
SDM = "`p.d.state_district_master`"


class BQ:
    """Answers uniqueness probes, existence lookups and COUNT(*) probes."""

    def __init__(self, unique=None, exists=True, count=0):
        self.unique, self.exists, self.count, self.ran = unique or {}, exists, count, []

    def run_select(self, sql):
        self.ran.append(sql)
        if "COUNT(DISTINCT" in sql:
            n, d = self.unique.get(next((k for k in self.unique if k in sql), ""), (10, 10))
            return QueryResult(columns=["n", "d"], rows=[{"n": n, "d": d}])
        if "WHERE `" in sql:  # existence lookup
            return QueryResult(columns=["n"], rows=[{"n": 1 if self.exists else 0}])
        return QueryResult(columns=["n"], rows=[{"n": self.count}])


@pytest.fixture(autouse=True)
def profile():
    P.set_profile(PROFILE)
    V._unique_cache.clear()
    V._exists_cache.clear()
    yield
    P.set_profile(None)


# ---------------------------------------------------------------- literals
def test_literal_not_in_data_is_flagged_with_real_values():
    msg = V.literal_check(f"SELECT COUNT(*) FROM {FR} WHERE facility_type_name = 'AIIMS'")
    assert "'AIIMS' is not a value stored in facility_registry.facility_type_name" in msg
    assert "'Pharmacy'" in msg


def test_region_name_used_as_state_is_flagged():
    sql = f"SELECT SUM(t.overall_count) FROM {TI} t JOIN {SDM} m ON t.state_code = m.state_code " \
          "AND t.district_code = m.district_code WHERE m.state_name = 'North East'"
    assert "'North East' is not a value stored in state_district_master.state_name" in V.literal_check(sql)


def test_case_rules_respected():
    ok = f"SELECT SUM(facility_count) FROM {SP} WHERE payment_status IN ('Pending', 'PENDING')"
    assert V.literal_check(ok) is None
    assert V.literal_check(f"SELECT 1 FROM {SP} WHERE UPPER(payment_status) = 'PENDING'") is None
    assert "'PENDING '" in V.literal_check(f"SELECT 1 FROM {SP} WHERE UPPER(payment_status) IN ('PENDING ')")
    assert "'pending'" in V.literal_check(f"SELECT 1 FROM {SP} WHERE payment_status = 'pending'")


def test_high_cardinality_column_checked_live():
    sql = f"SELECT 1 FROM {SDM} WHERE district_name = 'Atlantis'"
    assert "does not occur" in V.literal_check(sql, BQ(exists=False))
    V._exists_cache.clear()
    assert V.literal_check(sql, BQ(exists=True)) is None
    assert V.literal_check(sql) is None  # no BigQuery client: not checked


# ---------------------------------------------------------------- period
def test_invented_period_flagged_only_when_no_time_was_asked():
    sql = f"SELECT SUM(facility_count) FROM {SP} WHERE DATE(date_created) = CURRENT_DATE()"
    assert "INVENTED PERIOD" in V.period_check(sql, "How many payments are pending?", {})
    assert V.period_check(sql, "How many payments are pending today?", {}) is None
    assert V.period_check(sql, "pending payments", {"period": {"start": "2026-05-01"}}) is None
    assert V.period_check(sql, "pending payments", {}, clar_text="last month") is None


# ---------------------------------------------------------------- fan-out
def test_join_on_non_unique_keys_is_flagged():
    sql = f"SELECT m.state_name, SUM(t.overall_count) FROM {TI} t JOIN {SDM} m ON t.state_code = m.state_code GROUP BY 1"
    msg = V.fanout_check(sql, BQ(unique={"state_district_master": (783, 37)}))
    assert msg.startswith("DOUBLE COUNTING") and "783" in msg


def test_unique_join_distinct_subquery_and_count_distinct_pass():
    bq = BQ(unique={"state_district_master": (783, 783)})
    on_both = f"SELECT SUM(t.overall_count) FROM {TI} t JOIN {SDM} m ON t.state_code = m.state_code " \
              "AND t.district_code = m.district_code"
    assert V.fanout_check(on_both, bq) is None
    sub = f"SELECT SUM(t.overall_count) FROM {TI} t JOIN (SELECT DISTINCT state_code, state_name FROM {SDM}) m " \
          "ON t.state_code = m.state_code"
    assert V.fanout_check(sub, BQ(unique={"state_district_master": (783, 37)})) is None
    distinct = f"SELECT COUNT(DISTINCT t.hfr_id) FROM {FR} t JOIN {SDM} m ON t.state_code = m.state_code"
    assert V.fanout_check(distinct, BQ(unique={"state_district_master": (783, 37)})) is None


# ---------------------------------------------------------------- empty
def test_empty_diagnosis_names_the_condition_and_data_range():
    sql = f"SELECT SUM(facility_count) FROM {SP} WHERE state = 10 AND DATE(date_created) >= '2027-01-01'"
    why = V.diagnose_empty(sql, BQ(count=0))
    assert any("2027-01-01" in w and "2026-07-10" in w for w in why)


# ---------------------------------------------------------------- geography
def test_compass_district_without_its_state_is_uncertain_not_resolved():
    r = resolve_entities("how many abha ids are made in north east?")
    assert r["geography"] == []
    assert r["uncertain_geography"][0]["candidates"] == ["North East, Delhi"]
    r = resolve_entities("ABHA in North East district of Delhi")
    assert any(g["name"] == "North East" and g["level"] == "district" for g in r["geography"])
    assert resolve_entities("ABHA in East Godavari")["geography"][0]["name"] == "East Godavari"


# ---------------------------------------------------------------- obeys grounding
def _g(*filters):
    return {"filters": list(filters)}


GEO_NE = {"kind": "geography", "level": "state", "codes": list(range(11, 19)), "mention": "north east",
          "sql": "state_code IN (11..18)"}
PHARM = {"kind": "value", "mention": "pharmacies", "column": "facility_type_name", "values": ["Pharmacy"],
         "tables": ["facility_registry"], "sql": "facility_type_name = 'Pharmacy'",
         "alts": [{"column": "facility_type_name", "values": ["Pharmacy"], "tables": ["facility_registry"]}]}
AIIMS = {"kind": "name", "mention": "AIIMS", "values": ["AIIMS"], "sql": "UPPER(name) LIKE '%AIIMS%'"}


def test_coverage_passes_when_every_grounded_filter_is_applied():
    sql = f"SELECT COUNT(DISTINCT hfr_id) FROM {FR} WHERE facility_type_name = 'Pharmacy' " \
          "AND state_code IN (11,12,13,14,15,16,17,18) AND UPPER(facility_name) LIKE '%AIIMS%'"
    assert V.coverage_check(sql, _g(GEO_NE, PHARM, AIIMS)) == (None, [])


def test_coverage_flags_missing_filter_and_proposes_the_right_table():
    sql = f"SELECT SUM(registered_count) FROM `p.d.health_professionals_registry` WHERE hpr_type = 'p'"
    msg, add = V.coverage_check(sql, _g(PHARM))
    assert "DOES NOT MATCH THE FILTERS" in msg and add == ["facility_registry"]
    msg, _ = V.coverage_check(f"SELECT SUM(overall_count) FROM {TI} WHERE state_code IN (12,13)", _g(GEO_NE))
    assert "north east" in msg


def test_unasked_filter_is_flagged_but_asked_ones_pass():
    sql = f"SELECT COUNT(*) FROM {FR} WHERE facility_type_name = 'Hospital'"
    assert "DID NOT ASK" in V.unasked_check(sql, "How many AIIMS facilities?", None)
    assert V.unasked_check(sql, "How many hospitals are there?", None) is None
    ok = f"SELECT SUM(facility_count) FROM {SP} WHERE payment_status = 'SUCCESS'"
    assert V.unasked_check(ok, "total of successful payments", None) is None
    assert V.unasked_check(sql, "anything", _g(dict(PHARM, alts=[{"column": "facility_type_name",
                                                                  "values": ["Pharmacy"], "tables": []}]))) is None


# ---------------------------------------------------------------- lossy joins
SS = "`p.d.scan_and_share`"


class CovBQ:
    def __init__(self, hit, n):
        self.hit, self.n = hit, n

    def run_select(self, sql):
        return QueryResult(columns=["hit", "n"], rows=[{"hit": self.hit, "n": self.n}])


@pytest.fixture
def join_profile():
    tables = dict(PROFILE["tables"])
    tables["scan_share"] = {"rows": 10, "dates": {}, "text": {},
                            "columns": {"hip_id": "STRING", "facility_name": "STRING", "counts": "INT64"}}
    tables["facility_registry"] = dict(tables["facility_registry"], columns={
        "hfr_id": "STRING", "facility_name": "STRING", "facility_type_name": "STRING"})
    P.set_profile({"tables": tables})
    V._coverage_cache.clear()


def test_redundant_lossy_join_is_repaired(join_profile):
    sql = f"SELECT SUM(t1.counts) FROM {SS} t1 JOIN {FR} t2 ON t1.hip_id = t2.hfr_id " \
          "WHERE UPPER(t2.facility_name) LIKE '%AIIMS%'"
    msg, caveats = V.join_check(sql, CovBQ(1217, 16946))
    assert msg.startswith("UNNECESSARY JOIN") and "7%" in msg and caveats == []


def test_needed_lossy_join_passes_with_a_caveat(join_profile):
    sql = f"SELECT t2.facility_type_name, SUM(t1.counts) FROM {SS} t1 JOIN {FR} t2 ON t1.hip_id = t2.hfr_id GROUP BY 1"
    msg, caveats = V.join_check(sql, CovBQ(1217, 16946))
    assert msg is None and "7%" in caveats[0]
    V._coverage_cache.clear()
    assert V.join_check(sql, CovBQ(16900, 16946)) == (None, [])  # near-full coverage: nothing to say


def test_count_rows_on_an_aggregated_table_must_use_its_measure():
    from app.config import get_settings
    t = get_settings().table_map["scan_pay"]
    msg = V.measure_check(f"SELECT COUNT(*) FROM `{t}` WHERE payment_status = 'PENDING'")
    assert msg and "SUM(facility_count)" in msg
    assert V.measure_check(f"SELECT SUM(facility_count) FROM `{t}`") is None
    assert V.measure_check(f"SELECT COUNT(DISTINCT hfr_id) FROM `{t}`") is None   # counting entities
    f = get_settings().table_map["facility_registry"]
    assert V.measure_check(f"SELECT COUNT(*) FROM `{f}`") is None                 # no SUM measure in governance


def test_grounded_filter_must_not_be_widened():
    pending = {"kind": "value", "mention": "pending", "column": "payment_status", "values": ["PENDING", "Pending"],
               "tables": ["scan_pay"], "sql": "payment_status IN ('PENDING', 'Pending')",
               "alts": [{"column": "payment_status", "values": ["PENDING", "Pending"], "tables": ["scan_pay"]}]}
    wide = f"SELECT SUM(facility_count) FROM {SP} WHERE UPPER(payment_status) IN ('PENDING', 'FAIL', 'FAILURE')"
    msg, _ = V.coverage_check(wide, _g(pending))
    assert msg and "'FAIL'" in msg and "'FAILURE'" in msg
    exact = f"SELECT SUM(facility_count) FROM {SP} WHERE UPPER(payment_status) = 'PENDING'"
    assert V.coverage_check(exact, _g(pending)) == (None, [])


def test_breakdown_nobody_asked_for_is_flagged():
    grouped = f"SELECT state_code, SUM(overall_count) FROM {TI} WHERE state_code IN (11,12) GROUP BY state_code"
    total = f"SELECT SUM(overall_count) FROM {TI} WHERE state_code IN (11,12)"
    assert V.breakdown_check(grouped, "north east states mein kitne ABHA bane?")
    assert V.breakdown_check(grouped, "how many abha ids are made in north east?")
    assert V.breakdown_check(total, "how many abha ids are made in north east?") is None
    for asked in ("How many ABHA by state in the north east?", "ABHA per month in 2026",
                  "Which state has the most ABHA?", "how many ABHA in each north east state?",
                  "har rajya mein kitne ABHA bane?"):
        assert V.breakdown_check(grouped, asked) is None, asked
    assert V.breakdown_check(grouped, "how many ABHA in north east?", "Breakdown: by state") is None

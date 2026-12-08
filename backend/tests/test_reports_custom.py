"""Report Builder, saved metrics and reports (app/reports/custom.py, store.py, /reports/metrics, /reports/saved)."""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.db.bigquery_client as bqmod
from app.auth.jwt import create_token
from app.db.bigquery_client import QueryResult
from app.main import app
from app.query_log import logger as L
from app.reports import compute as C
from app.reports import custom as U
from app.reports import narrate as N
from app.reports import store as S

T = "`p.d.scan_and_share`"
MAY = (date(2026, 5, 1), date(2026, 6, 1))
APR = (date(2026, 4, 1), date(2026, 5, 1))


# ---- moving a query to another period -----------------------------------------------------
def test_move_period_rewrites_only_its_own_dates():
    sql = (f"SELECT SUM(counts) AS n FROM {T} WHERE DATE(date_created) >= '2026-05-01' "
           f"AND DATE(date_created) < '2026-06-01'")
    out = U.move_period(sql, MAY, APR)
    assert "'2026-04-01'" in out and "'2026-05-01'" in out and "'2026-06-01'" not in out
    inclusive = f"SELECT SUM(counts) FROM {T} WHERE DATE(date_created) BETWEEN '2026-05-01' AND '2026-05-31'"
    assert "'2026-04-30'" in U.move_period(inclusive, MAY, APR)


@pytest.mark.parametrize("sql", [
    # a second period (a comparison) is not the metric's own period
    f"SELECT SUM(IF(DATE(date_created) >= '2026-05-01' AND DATE(date_created) < '2026-06-01', counts, 0)) a, "
    f"SUM(IF(DATE(date_created) >= '2026-04-01' AND DATE(date_created) < '2026-05-01', counts, 0)) b FROM {T}",
    f"SELECT SUM(counts) FROM {T} WHERE DATE(date_created) >= DATE_SUB('2026-06-01', INTERVAL 1 MONTH)",
    f"SELECT SUM(counts) FROM {T} WHERE EXTRACT(YEAR FROM date_created) = 2026 AND DATE(date_created) >= '2026-05-01'"
    f" AND DATE(date_created) < '2026-06-01'",
    f"SELECT SUM(counts) FROM {T}",  # no dates at all: not period-bound
])
def test_move_period_refuses_anything_unsure(sql):
    assert U.move_period(sql, MAY, APR) is None


# ---- shape, unit, additivity ----------------------------------------------------------------
def test_detect_shapes():
    assert U.detect(["n"], [{"n": 5}])["shape"] == "value"
    v = U.detect(["state_name", "n"], [{"state_name": "Bihar", "n": 5}])
    assert v["shape"] == "value" and v["label_col"] == "state_name"
    assert U.detect(["month", "n"], [{"month": "2026-04", "n": 1}, {"month": "2026-05", "n": 2}])["shape"] == "trend"
    assert U.detect(["d", "n"], [{"d": "2026-04-01", "n": 1}, {"d": "2026-04-02", "n": 2}])["shape"] == "trend"
    assert U.detect(["state", "n"], [{"state": "A", "n": 1}, {"state": "B", "n": 2}])["shape"] == "ranking"
    # anything else is a plain table: nothing is derived from it
    assert U.detect(["state", "n", "pct"], [{"state": "A", "n": 1, "pct": 5.0}] * 2)["shape"] == "list"
    assert U.detect(["state", "district", "n"], [{"state": "A", "district": "x", "n": 1}] * 2)["shape"] == "list"
    assert U.detect(["a", "b"], [{"a": 1, "b": 2}])["shape"] == "list"


def test_unit_from_name_or_expression():
    sql = "SELECT SUM(t1.payment_amount) FROM `p.d.scan_pay_count` AS t1"
    assert U.unit_for("f0_", U._value_text(sql, "f0_", ["f0_"])) == "rupees"
    assert U.unit_for("success_pct") == "percent"
    assert U.unit_for("x", "SAFE_DIVIDE(SUM(a), SUM(b)) * 100") == "percent"
    assert U.unit_for("total_abha") == "count"


@pytest.mark.parametrize("sql,col,ok", [
    (f"SELECT state, SUM(counts) AS n FROM {T} GROUP BY 1", "n", True),
    (f"SELECT state, COUNT(*) AS n FROM {T} GROUP BY 1", "n", True),
    (f"WITH x AS (SELECT state, SUM(counts) AS total FROM {T} GROUP BY 1) SELECT s.name, x.total FROM x "
     f"JOIN `p.d.state_district_master` s ON s.state_code = x.state", "total", True),
    (f"SELECT state, COUNT(DISTINCT hip_id) AS n FROM {T} GROUP BY 1", "n", False),
    (f"SELECT state, AVG(counts) AS n FROM {T} GROUP BY 1", "n", False),
    (f"SELECT state, SUM(a) / SUM(b) AS n FROM {T} GROUP BY 1", "n", False),
    (f"SELECT state, SUM(counts) / SUM(SUM(counts)) OVER () AS n FROM {T} GROUP BY 1", "n", False),
    (f"SELECT state, SUM(counts) AS avg_n FROM {T} GROUP BY 1", "avg_n", False),
])
def test_additive_only_for_plain_sums_and_counts(sql, col, ok):
    assert U.is_additive(sql, col) is ok


def test_grain_and_partial_buckets():
    assert U.guess_grain(["2026-04-01", "2026-05-01", "2026-06-01"]) == "month"
    assert U.guess_grain(["2026-04", "2026-05"]) == "month"
    assert U.guess_grain(["2026-04-05", "2026-04-12"]) == "week"
    assert U.guess_grain(["2026-04-01", "2026-04-02"]) == "day"
    assert U.guess_grain(["North", "South"]) is None
    labels = ["2026-04-01", "2026-05-01", "2026-06-01", "2026-07-01"]
    # the data ends on 10 July: July is partial; April starts inside the period
    assert U.partial_buckets(labels, "month", date(2026, 4, 1), None, (date(2026, 1, 1), date(2026, 7, 10))) == \
        ["2026-07-01"]
    assert U.partial_buckets(labels, "month", date(2026, 4, 15), None, None) == ["2026-04-01"]


# ---- a block from a saved metric -------------------------------------------------------------
def _rec(**kw):
    base = {"id": 7, "name": "My metric", "description": "", "question": "q", "sql": "", "period": None,
            "place": "All India", "shape": "ranking", "unit": "count", "measure": "N", "label_col": "state",
            "value_col": "n", "redatable": False, "additive": True}
    return base | kw


def _fake_run(columns, rows):
    return lambda sql, role: (columns, rows)


def test_ranking_block_sorted_and_cut_lists_have_no_shares(monkeypatch):
    sql = f"SELECT state, SUM(counts) AS n FROM {T} GROUP BY 1 ORDER BY n ASC LIMIT 3"
    monkeypatch.setattr(U, "run_checked", _fake_run(["state", "n"], [{"state": "A", "n": 1}, {"state": "B", "n": 5},
                                                                    {"state": "C", "n": 3}]))
    b = U.compute(_rec(sql=sql), *APR, None, "viewer")
    assert [r["label"] for r in b["rows"]] == ["B", "C", "A"]  # "leads" must be true
    assert b["metric"]["top_n"] == 3 and "share_display" not in b["facts"]["top"][0]
    assert "Uses all available data" in b["coverage"]["note"]


def test_non_additive_ranking_has_no_total_shares_or_pie(monkeypatch):
    sql = f"SELECT state, AVG(counts) AS n FROM {T} GROUP BY 1"
    monkeypatch.setattr(U, "run_checked", _fake_run(["state", "n"], [{"state": "A", "n": 1.5}, {"state": "B", "n": 2}]))
    b = U.compute(_rec(sql=sql, additive=False), *APR, 10, "viewer")
    assert "total_display" not in b["facts"] and "share_display" not in b["facts"]["top"][0]
    assert "pie" not in b["metric"]["charts"] and b["metric"]["additive"] is False
    assert "state filter does not apply" in b["coverage"]["note"]


def test_redatable_value_follows_report_period(monkeypatch):
    sql = f"SELECT SUM(counts) AS n FROM {T} WHERE DATE(date_created) >= '2026-05-01' AND DATE(date_created) < '2026-06-01'"
    ran = []
    monkeypatch.setattr(U, "run_checked", lambda s, role: (ran.append(s), (["n"], [{"n": 42}]))[1])
    monkeypatch.setattr(U, "_data_bounds", lambda s: (date(2025, 1, 1), date(2026, 7, 10)))
    rec = _rec(sql=sql, shape="value", label_col=None, redatable=True,
               period={"start": "2026-05-01", "end": "2026-06-01", "label": "May 2026"})
    b = U.compute(rec, *APR, None, "viewer")
    assert "'2026-04-01'" in ran[0] and b["period_label"] == "April 2026" and b["facts"]["value_display"] == "42"
    assert "previous_display" not in b["facts"]  # no comparison for saved metrics
    assert b["metric"]["period_bound"] is True and not b["coverage"]["note"]


def test_fixed_value_keeps_its_period_and_label(monkeypatch):
    monkeypatch.setattr(U, "run_checked", _fake_run(["state_name", "n"], [{"state_name": "Bihar", "n": 9}]))
    rec = _rec(sql=f"SELECT 1 FROM {T}", shape="value", label_col="state_name",
               period={"start": "2026-05-01", "end": "2026-06-01", "label": "May 2026"})
    b = U.compute(rec, *APR, None, "viewer")
    assert b["period_label"] == "May 2026" and b["facts"]["label"] == "Bihar"
    assert "Fixed to the period it was built for (May 2026)" in b["coverage"]["note"]


def test_trend_partial_month_not_peak(monkeypatch):
    rows = [{"month": "2026-07-01", "n": 900}, {"month": "2026-05-01", "n": 100}, {"month": "2026-06-01", "n": 200}]
    monkeypatch.setattr(U, "run_checked", _fake_run(["month", "n"], rows))
    monkeypatch.setattr(U, "_data_bounds", lambda s: (date(2025, 1, 1), date(2026, 7, 10)))
    b = U.compute(_rec(sql=f"SELECT 1 FROM {T}", shape="trend", label_col="month"), *APR, None, "viewer")
    assert [r["period"] for r in b["rows"]] == ["May 2026", "Jun 2026", "Jul 2026"]
    f = b["facts"]
    assert f["partial_periods"] == ["Jul 2026"] and f["peak"]["period"] == "Jun 2026"
    assert f["change_first_to_last_full"]["from"] == "May 2026" and f["change_first_to_last_full"]["to"] == "Jun 2026"


def test_list_block_is_a_plain_table_with_code_analysis(monkeypatch):
    monkeypatch.setattr(U, "run_checked", _fake_run(["state", "n", "pct"], [{"state": "A", "n": 1, "pct": 2.0}]))
    b = U.compute(_rec(sql=f"SELECT 1 FROM {T}", shape="list"), *APR, None, "viewer")
    assert b["metric"]["shape"] == "list" and b["columns"] == ["state", "n", "pct"]
    a = N.analyse_block(b)
    assert a["source"] == "code" and "1 row" in a["text"]


# ---- saving from a chat answer: own successful answers only ---------------------------------
def _logged(tmp_path, monkeypatch, sql, status="success", user="senior", period=None):
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    L.init_db()
    return L.log_query(session_id="s", user_id=user, user_role="senior_analyst", original_question="how many?",
                       resolved_geography=[{"name": "Bihar"}], resolved_period=period, generated_sql=sql,
                       execution_status=status, error_message=None, row_count=1, response_shown="x")


def test_build_from_own_successful_answer(tmp_path, monkeypatch):
    sql = f"SELECT SUM(counts) AS n FROM {T} WHERE DATE(date_created) >= '2026-05-01' AND DATE(date_created) < '2026-06-01'"
    qid = _logged(tmp_path, monkeypatch, sql, period={"start": "2026-05-01", "end": "2026-06-01", "label": "May 2026"})
    monkeypatch.setattr(U, "run_checked", _fake_run(["n"], [{"n": 3}]))
    rec = U.build("senior", "senior_analyst", qid, "S&S", None, meaning="Scan & Share transactions in Bihar")
    assert rec["sql"] == sql and rec["shape"] == "value" and rec["redatable"] is True
    assert rec["place"] == "Bihar" and rec["question"] == "Scan & Share transactions in Bihar"
    with pytest.raises(U.CustomError):
        U.build("someone_else", "senior_analyst", qid, "x", None)


def test_build_refuses_failed_answer(tmp_path, monkeypatch):
    qid = _logged(tmp_path, monkeypatch, f"SELECT 1 FROM {T}", status="error")
    with pytest.raises(U.CustomError):
        U.build("senior", "senior_analyst", qid, "x", None)


def test_run_checked_applies_guardrails():
    with pytest.raises(U.CustomError):
        U.run_checked("DELETE FROM `p.d.scan_and_share` WHERE TRUE", "admin")


# ---- store: private per user ------------------------------------------------------------------
def test_store_is_per_user(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "r.sqlite")
    mid = S.add_metric("a", _rec(sql="SELECT 1"))
    assert S.get_metric("a", mid)["additive"] is True and S.get_metric("b", mid) is None
    assert not S.delete_metric("b", mid) and S.delete_metric("a", mid) and S.list_metrics("a") == []
    rid = S.save_report("a", "R", {"blocks": []})
    assert S.save_report("a", "R2", {"blocks": [1]}, rid) == rid and S.get_report("a", rid)["title"] == "R2"
    assert S.save_report("b", "X", {}, rid) != rid  # someone else's id never overwrites
    assert S.get_report("b", rid) is None


# ---- endpoints ----------------------------------------------------------------------------------
def _h(user="senior", role="senior_analyst"):
    return {"Authorization": f"Bearer {create_token(user, role)}"}


class BQ:
    def __init__(self, columns, rows):
        self.columns, self.rows = columns, rows

    def run_select(self, q, max_rows=None):
        return QueryResult(columns=self.columns, rows=self.rows, row_count=len(self.rows))


def test_metric_endpoints_and_block(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "r.sqlite")
    C._cache.clear()
    sql = f"SELECT state, SUM(counts) AS n FROM {T} GROUP BY 1"
    qid = _logged(tmp_path, monkeypatch, sql)
    monkeypatch.setattr(bqmod, "get_bigquery_client", lambda: BQ(["state", "n"], [{"state": "A", "n": 2},
                                                                                {"state": "B", "n": 6}]))
    c = TestClient(app)
    r = c.post("/reports/metrics", json={"query_id": qid, "name": "By state"}, headers=_h())
    assert r.status_code == 200, r.text
    meta = r.json()
    assert meta["id"].startswith("custom:") and meta["shape"] == "ranking" and meta["additive"] is True
    assert [m["id"] for m in c.get("/reports/metrics", headers=_h()).json()["metrics"]] == [meta["id"]]
    # someone else cannot use or see it
    assert c.get("/reports/metrics", headers=_h("eval", "senior_analyst")).json()["metrics"] == []
    other = c.post("/reports/block", json={"metric": meta["id"], "start": "2026-04-01", "end": "2026-05-01"},
                   headers=_h("eval", "senior_analyst")).json()
    assert other.get("error")
    blk = c.post("/reports/block", json={"metric": meta["id"], "start": "2026-04-01", "end": "2026-05-01"},
                 headers=_h()).json()
    assert not blk.get("error") and blk["rows"][0] == {"label": "B", "value": 6.0}
    assert blk["facts"]["top"][0]["share_display"] == "75.0%"
    num = meta["id"].split(":")[1]
    assert c.delete(f"/reports/metrics/{num}", headers=_h("eval", "senior_analyst")).status_code == 404
    assert c.delete(f"/reports/metrics/{num}", headers=_h()).status_code == 200
    gone = c.post("/reports/block", json={"metric": meta["id"], "start": "2026-04-01", "end": "2026-05-01"},
                  headers=_h()).json()
    assert "not found" in gone["error"]


def test_saving_someone_elses_answer_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "r.sqlite")
    qid = _logged(tmp_path, monkeypatch, f"SELECT SUM(counts) AS n FROM {T}")
    r = TestClient(app).post("/reports/metrics", json={"query_id": qid, "name": "x"}, headers=_h("eval", "viewer"))
    assert r.status_code == 400


def test_saved_report_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "r.sqlite")
    c = TestClient(app)
    spec = {"title": "Mine", "start": "2026-04-01", "end": "2026-05-01", "state_code": None,
            "blocks": [{"metric": "abha_created", "chart": "tile"}]}
    rid = c.post("/reports/saved", json=spec, headers=_h()).json()["id"]
    assert c.post("/reports/saved", json=spec | {"id": rid, "title": "Mine 2"}, headers=_h()).json()["id"] == rid
    assert [r["title"] for r in c.get("/reports/saved", headers=_h()).json()["reports"]] == ["Mine 2"]
    assert c.get(f"/reports/saved/{rid}", headers=_h()).json()["spec"]["blocks"][0]["metric"] == "abha_created"
    assert c.get(f"/reports/saved/{rid}", headers=_h("eval", "viewer")).status_code == 404
    assert c.post("/reports/saved", json=spec | {"end": "2026-03-01"}, headers=_h()).status_code == 400
    assert c.delete(f"/reports/saved/{rid}", headers=_h()).status_code == 200
    assert c.get("/reports/saved", headers=_h()).json()["reports"] == []


# ---- place and dates read from the SQL (a follow-up can carry them from the conversation) ----
def test_place_in_sql(monkeypatch):
    monkeypatch.setattr(U, "_geo_names", lambda: ({10: "Bihar", 9: "Uttar Pradesh"}, {230: "Patna, Bihar"}))
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} WHERE state_code = 10") == "Bihar"
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} WHERE t.state_code IN (10, 9)") == "Bihar, Uttar Pradesh"
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} WHERE district_code = 230") == "Patna, Bihar"
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} WHERE UPPER(state_name) = 'BIHAR'") == "Bihar"
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} WHERE state_code = 99") == "Place as filtered in the saved query"
    # a join between two tables' codes is not a place filter
    assert U.place_in_sql(f"SELECT COUNT(*) FROM {T} a JOIN `p.d.state_district_master` b "
                          f"ON a.state_code = b.state_code") is None


def test_dates_in_sql():
    assert U.dates_in_sql(f"SELECT 1 FROM {T} WHERE DATE(date_created) >= '2026-04-01'") == "Dates as set in the saved query"
    assert "relative" in U.dates_in_sql(f"SELECT 1 FROM {T} WHERE date_created >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)")
    assert U.dates_in_sql(f"SELECT 1 FROM {T}") is None


def test_follow_up_without_logged_context_is_labelled_from_sql(tmp_path, monkeypatch):
    sql = (f"SELECT DATE(date_created) AS d, SUM(counts) AS n FROM {T} WHERE state_code = 10 "
           f"AND DATE(date_created) >= '2026-04-01' GROUP BY 1")
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    L.init_db()
    qid = L.log_query(session_id="s", user_id="senior", user_role="senior_analyst", original_question="and daily?",
                      resolved_geography=[], resolved_period=None, generated_sql=sql, execution_status="success",
                      error_message=None, row_count=2, response_shown="x")
    monkeypatch.setattr(U, "_geo_names", lambda: ({10: "Bihar"}, {}))
    monkeypatch.setattr(U, "run_checked", _fake_run(["d", "n"], [{"d": "2026-04-01", "n": 1}, {"d": "2026-04-02", "n": 2}]))
    rec = U.build("senior", "senior_analyst", qid, "Daily", None)
    assert rec["place"] == "Bihar" and rec["period"] == {"label": "Dates as set in the saved query"}
    assert rec["redatable"] is False
    rec["id"] = 1
    b = U.compute(rec, *APR, None, "viewer")
    assert b["place"] == "Bihar" and b["period_label"] == "Dates as set in the saved query"
    assert "Fixed to the dates set in its query" in b["coverage"]["note"]


def test_capped_list_says_so(monkeypatch):
    monkeypatch.setattr(U, "run_checked", _fake_run(["a", "b", "n"], [{"a": "x", "b": "y", "n": 1}] * 3))
    b = U.compute(_rec(sql=f"SELECT a, b, n FROM {T} LIMIT 3", shape="list"), *APR, None, "viewer")
    assert "first 3 rows only" in b["coverage"]["note"]


# ---- no comparison in the facts: an analysis that claims a rise or fall is not accepted ------
class _LLM:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def generate_json(self, system, user, schema=None, schema_name=None):
        self.calls.append(user)
        return {"analysis": self.replies.pop(0)}


def test_change_claims_without_a_comparison_are_rejected(monkeypatch):
    import app.nl_to_sql.client as LC

    monkeypatch.setattr(U, "run_checked", _fake_run(["n"], [{"n": 826464}]))
    b = U.compute(_rec(sql=f"SELECT 1 FROM {T}", shape="value", label_col=None), *APR, None, "viewer")
    llm = _LLM(["Bihar created 8,26,464 IDs, an increase over the period.", "It rose again to 8,26,464."])
    monkeypatch.setattr(LC, "get_llm_client", lambda: llm)
    a = N.analyse_block(b)
    assert a["source"] == "code" and "increase" not in a["text"] and len(llm.calls) == 2
    assert "no comparison" in llm.calls[1]
    llm = _LLM(["8,26,464 ABHA IDs were created in this period."])
    monkeypatch.setattr(LC, "get_llm_client", lambda: llm)
    assert N.analyse_block(b)["source"] == "model"


def test_change_words_ignore_falls_under():
    assert N._change_words("Most facilities fall under private ownership.") == []
    assert N._change_words("Payments fell sharply.") == ["fell"]


def test_field_names_in_the_prose_are_rejected(monkeypatch):
    import app.nl_to_sql.client as LC

    monkeypatch.setattr(U, "run_checked", _fake_run(["state", "n"], [{"state": "A", "n": 51956}, {"state": "B", "n": 2}]))
    b = U.compute(_rec(sql=f"SELECT 1 FROM {T}"), *APR, None, "viewer")
    llm = _LLM(['A leads with _display: "51,956".', "A leads with 51,956."])
    monkeypatch.setattr(LC, "get_llm_client", lambda: llm)
    a = N.analyse_block(b)
    assert a == {"text": "A leads with 51,956.", "source": "model"} and "field names" in llm.calls[1]
    assert N._leaks("Bihar leads with 30.2% of the total.") == []


def test_a_stored_reply_is_checked_again(monkeypatch):
    import app.nl_to_sql.client as LC
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "llm_cache", True)
    monkeypatch.setattr(U, "run_checked", _fake_run(["n"], [{"n": 42}]))
    b = U.compute(_rec(sql=f"SELECT 1 FROM {T}", shape="value", label_col=None), *APR, None, "viewer")
    N._store(N._cache_key(N._BLOCK_SYSTEM, N.block_prompt(b)), {"text": "It rose to 42.", "source": "model"})
    llm = _LLM(["42 in this period."])
    monkeypatch.setattr(LC, "get_llm_client", lambda: llm)
    assert N.analyse_block(b)["text"] == "42 in this period." and len(llm.calls) == 1

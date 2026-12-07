"""Headline tile comparison: offered only when certainly like-for-like."""
from __future__ import annotations

import pytest

from app.chat.compare import previous_period_sql
from app.semantic import profile

SS = "`p.d.scan_and_share`"
MAY = {"start": "2026-05-01", "end": "2026-06-01", "label": "May 2026"}


@pytest.fixture(autouse=True)
def prof():
    profile.set_profile({"tables": {
        "scan_share": {"dates": {"date_created": ["2026-04-01 00:00:00", "2026-07-10 00:00:00"]}},
        "facility_registry": {"dates": {"verified_date": ["2026-01-01", "2026-07-10"]}},
    }})
    yield
    profile.set_profile(None)


def test_simple_month_moves_to_previous_month():
    sql = f"SELECT SUM(counts) AS n FROM {SS} WHERE date_created >= '2026-05-01' AND date_created < '2026-06-01'"
    out = previous_period_sql(sql, MAY)
    assert out is not None
    prev, label = out
    assert "'2026-04-01'" in prev and "'2026-05-01'" in prev and "'2026-06-01'" not in prev
    assert label == "April 2026"


def test_inclusive_between_and_timestamps():
    sql = (f"SELECT SUM(counts) AS n FROM {SS} WHERE DATE(date_created) BETWEEN DATE '2026-05-01' "
           f"AND DATE '2026-05-31'")
    prev, _ = previous_period_sql(sql, MAY)
    assert "'2026-04-01'" in prev and "'2026-04-30'" in prev


def test_two_months_compare_with_the_two_before():
    per = {"start": "2026-05-01", "end": "2026-07-01"}
    fr = "`p.d.health_facility_registry`"
    sql = f"SELECT COUNT(*) n FROM {fr} WHERE verified_date >= '2026-05-01' AND verified_date < '2026-07-01'"
    prev, label = previous_period_sql(sql, per)
    assert "'2026-03-01'" in prev and label == "Mar 2026 – Apr 2026"


@pytest.mark.parametrize("sql,period", [
    # previous month (March) not in the Scan & Share data (starts April)
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-04-01' AND date_created < '2026-05-01'",
     {"start": "2026-04-01", "end": "2026-05-01"}),
    # current month not complete in the data (ends 10 Jul)
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-07-01' AND date_created < '2026-08-01'",
     {"start": "2026-07-01", "end": "2026-08-01"}),
    # not whole months (rolling window)
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-04-06' AND date_created < '2026-07-06'",
     {"start": "2026-04-06", "end": "2026-07-06"}),
    # other date logic in the query
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-05-01' AND date_created < '2026-06-01' "
     f"AND EXTRACT(MONTH FROM date_created) = 5", MAY),
    # another date literal
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-05-01' AND date_created < '2026-06-01' "
     f"AND date_created <> '2026-05-15'", MAY),
    # a bare year number
    (f"SELECT SUM(counts) n FROM {SS} WHERE date_created >= '2026-05-01' AND date_created < '2026-06-01' "
     f"AND EXTRACT(YEAR FROM date_created) = 2026", MAY),
    # not filtered by the period's dates at all
    (f"SELECT SUM(counts) n FROM {SS}", MAY),
    # no period
    (f"SELECT SUM(counts) n FROM {SS}", None),
])
def test_refused_when_not_like_for_like(sql, period):
    assert previous_period_sql(sql, period) is None


def test_endpoint_owner_only_and_change(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import app.db.bigquery_client as bqmod
    from app.auth.jwt import create_token
    from app.db.bigquery_client import QueryResult
    from app.main import app
    from app.query_log import logger as L

    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    L.init_db()
    sql = f"SELECT SUM(counts) AS n FROM {SS} WHERE date_created >= '2026-05-01' AND date_created < '2026-06-01'"

    def log(status="success"):
        return L.log_query(session_id="s", user_id="analyst", user_role="analyst", original_question="q",
                           resolved_geography=None, resolved_period=MAY, generated_sql=sql,
                           execution_status=status, error_message=None, row_count=1, response_shown="x")

    class BQ:
        def run_select(self, q, max_rows=None):
            return QueryResult(columns=["n"], rows=[{"n": 120 if "2026-06-01" in q else 100}], row_count=1)

    monkeypatch.setattr(bqmod, "get_bigquery_client", lambda: BQ())
    c = TestClient(app)
    h = lambda u: {"Authorization": f"Bearer {create_token(u, u)}"}  # noqa: E731
    qid = log()
    r = c.post("/chat/compare", json={"query_id": qid}, headers=h("analyst")).json()
    assert r == {"available": True, "previous_value": 100.0, "previous_label": "April 2026",
                 "change_pct": 20.0, "current_value": 120.0}
    assert c.post("/chat/compare", json={"query_id": qid}, headers=h("viewer")).status_code == 404
    bad = log(status="error")
    assert c.post("/chat/compare", json={"query_id": bad}, headers=h("analyst")).json() == {"available": False}

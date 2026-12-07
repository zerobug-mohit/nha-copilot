"""'Next 100 rows' (app/chat/paging.py): own answers only, lists only, capped pages, a ceiling."""
from fastapi.testclient import TestClient

import app.db.bigquery_client as bqmod
from app.auth.jwt import create_token
from app.config import get_settings
from app.db.bigquery_client import QueryResult
from app.main import app
from app.query_log import logger as L

LIST_SQL = ("SELECT DISTINCT facility_name FROM `p.d.health_facility_registry` "
            "ORDER BY 1 NULLS LAST LIMIT 100")


class BQ:
    def __init__(self, total):
        self.total, self.ran = total, []

    def run_select(self, q, max_rows=None):
        import re
        self.ran.append(q)
        off = int(re.search(r"OFFSET (\d+)", q).group(1))
        lim = int(re.search(r"LIMIT (\d+)", q).group(1))
        rows = [{"facility_name": f"F{i}"} for i in range(off, min(self.total, off + lim))]
        return QueryResult(columns=["facility_name"], rows=rows, row_count=len(rows))


def _setup(tmp_path, monkeypatch, sql=LIST_SQL, status="success", total=250):
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    L.init_db()
    qid = L.log_query(session_id="s", user_id="senior", user_role="senior_analyst", original_question="q",
                      resolved_geography=None, resolved_period=None, generated_sql=sql, execution_status=status,
                      error_message=None, row_count=100, response_shown="x")
    bq = BQ(total)
    monkeypatch.setattr(bqmod, "get_bigquery_client", lambda: bq)
    return qid, bq, TestClient(app)


def _h(user, role):
    return {"Authorization": f"Bearer {create_token(user, role)}"}


def test_next_page_then_last_page(tmp_path, monkeypatch):
    qid, bq, c = _setup(tmp_path, monkeypatch)
    r = c.post("/chat/page", json={"query_id": qid, "offset": 100}, headers=_h("senior", "senior_analyst")).json()
    assert len(r["rows"]) == 100 and r["rows"][0]["facility_name"] == "F100" and r["has_more"] is True
    assert "OFFSET 100" in bq.ran[-1] and "LIMIT 101" in bq.ran[-1]
    r = c.post("/chat/page", json={"query_id": qid, "offset": 200}, headers=_h("senior", "senior_analyst")).json()
    assert len(r["rows"]) == 50 and r["has_more"] is False and r["limit_reached"] is False


def test_ceiling_reached(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "guard_max_paged_rows", 200)
    qid, _, c = _setup(tmp_path, monkeypatch, total=5000)
    r = c.post("/chat/page", json={"query_id": qid, "offset": 100}, headers=_h("senior", "senior_analyst")).json()
    assert len(r["rows"]) == 100 and r["has_more"] is False and r["limit_reached"] is True
    r = c.post("/chat/page", json={"query_id": qid, "offset": 200}, headers=_h("senior", "senior_analyst")).json()
    assert r["rows"] == [] and r["limit_reached"] is True


def test_only_own_list_answers(tmp_path, monkeypatch):
    qid, _, c = _setup(tmp_path, monkeypatch)
    assert c.post("/chat/page", json={"query_id": qid, "offset": 100}, headers=_h("other", "admin")).status_code == 404
    agg, _, c = _setup(tmp_path, monkeypatch, sql="SELECT state_code, COUNT(*) n FROM `p.d.health_facility_registry` GROUP BY 1")
    assert c.post("/chat/page", json={"query_id": agg, "offset": 100}, headers=_h("senior", "senior_analyst")).status_code == 400
    bad, _, c = _setup(tmp_path, monkeypatch, status="error")
    assert c.post("/chat/page", json={"query_id": bad, "offset": 100}, headers=_h("senior", "senior_analyst")).status_code == 400


def test_role_limits_still_apply(tmp_path, monkeypatch):
    qid, _, c = _setup(tmp_path, monkeypatch)
    # an analyst cannot page a facility-level list, even their own (role check re-runs on every page)
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    qid2 = L.log_query(session_id="s", user_id="analyst", user_role="analyst", original_question="q",
                       resolved_geography=None, resolved_period=None, generated_sql=LIST_SQL,
                       execution_status="success", error_message=None, row_count=100, response_shown="x")
    assert c.post("/chat/page", json={"query_id": qid2, "offset": 100}, headers=_h("analyst", "analyst")).status_code == 400

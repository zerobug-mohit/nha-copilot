"""👍/👎 feedback on answers (query_log.logger + /feedback)."""
from __future__ import annotations

import pytest

from app.query_log import logger as L


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "DB_PATH", tmp_path / "q.sqlite")
    L.init_db()


def _answer(user="u1"):
    return L.log_query(session_id="s", user_id=user, user_role="analyst", original_question="ABHA in Bihar",
                       resolved_geography=None, resolved_period=None, generated_sql="SELECT 1",
                       execution_status="success", error_message=None, row_count=1, response_shown="42")


def test_feedback_saved_and_latest_vote_wins(db):
    qid = _answer()
    assert L.save_feedback(query_id=qid, user_id="u1", user_role="analyst", rating="down", reason="wrong state")
    assert L.save_feedback(query_id=qid, user_id="u1", user_role="analyst", rating="up", reason=None)
    rows = L.fetch_feedback()
    assert len(rows) == 1 and rows[0]["rating"] == "up" and rows[0]["original_question"] == "ABHA in Bihar"


def test_cannot_rate_someone_elses_answer(db):
    qid = _answer(user="u1")
    assert not L.save_feedback(query_id=qid, user_id="u2", user_role="viewer", rating="down", reason=None)
    assert not L.save_feedback(query_id="nope", user_id="u1", user_role="viewer", rating="up", reason=None)
    assert L.fetch_feedback() == []


def test_endpoint(db):
    from fastapi.testclient import TestClient

    from app.auth.jwt import create_token
    from app.main import app

    qid = _answer(user="analyst")
    c = TestClient(app)
    h = {"Authorization": f"Bearer {create_token('analyst', 'analyst')}"}
    assert c.post("/feedback", json={"query_id": qid, "rating": "down", "reason": "x"}, headers=h).status_code == 200
    assert c.post("/feedback", json={"query_id": qid, "rating": "meh"}, headers=h).status_code == 422
    assert c.get("/feedback", headers=h).status_code == 403  # admin only

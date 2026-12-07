"""Place suggestions endpoint (/meta/places): role-aware."""
from fastapi.testclient import TestClient

from app.auth.jwt import create_token
from app.main import app


def _get(role):
    c = TestClient(app)
    return c.get("/meta/places", headers={"Authorization": f"Bearer {create_token(role, role)}"}).json()


def test_viewer_gets_states_only():
    p = _get("viewer")
    assert "Bihar" in p["states"] and p["districts"] == []


def test_analyst_gets_districts_with_state():
    p = _get("analyst")
    names = {(d["name"], d["state"]) for d in p["districts"]}
    assert len(p["districts"]) > 500
    assert len({s for n, s in names if n == "Hamirpur"}) >= 2  # same name, two states

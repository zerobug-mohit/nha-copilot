"""Data-probe answers persist across restarts and are dropped when the data changes."""
from __future__ import annotations

from app.semantic import probe_cache
from app.semantic import profile as P


def _setup(monkeypatch, tmp_path, built_at):
    monkeypatch.setattr(P, "_pinned", False)
    monkeypatch.setattr(P, "get_profile", lambda *a, **k: {"dataset": "p.d", "built_at": built_at, "tables": {}})
    monkeypatch.setattr(P, "_path", lambda: tmp_path / "data_profile.json")
    monkeypatch.setattr(probe_cache, "_data", None)


def test_answers_survive_a_restart_and_reset_with_a_new_profile(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, 1.0)
    probe_cache.put("unique", ("state_district_master", ["state_code"]), [783, 37])
    monkeypatch.setattr(probe_cache, "_data", None)  # "restart": memory gone, file stays
    assert probe_cache.get("unique", ("state_district_master", ["state_code"])) == [783, 37]
    assert (tmp_path / "data_profile.probes.json").exists()
    _setup(monkeypatch, tmp_path, 2.0)  # profile rebuilt → data may have changed
    assert probe_cache.get("unique", ("state_district_master", ["state_code"])) is None


def test_off_while_a_profile_is_pinned(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, 1.0)
    monkeypatch.setattr(P, "_pinned", True)
    probe_cache.put("determined", ("t", ["a"], ["b"]), True)
    assert probe_cache.get("determined", ("t", ["a"], ["b"])) is None
    assert not (tmp_path / "data_profile.probes.json").exists()

"""Shared test setup."""
from __future__ import annotations

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def _no_llm_cache(monkeypatch, tmp_path):
    """Tests never read or write the real reply cache (a test that needs it turns
    it on, with its own file)."""
    monkeypatch.setattr(get_settings(), "llm_cache", False)
    monkeypatch.setattr(get_settings(), "llm_cache_path", str(tmp_path / "llm_cache.sqlite"))


@pytest.fixture(autouse=True)
def _test_dataset(monkeypatch):
    """Test SQL uses `p.d.<table>`: point the guardrail table allowlist there."""
    monkeypatch.setattr(get_settings(), "gcp_project", "p")
    monkeypatch.setattr(get_settings(), "bq_dataset", "d")

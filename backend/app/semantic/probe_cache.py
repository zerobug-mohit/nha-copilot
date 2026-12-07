"""Disk cache for data probes (is a key unique? does a code determine a name?).

The SQL checks and fixers ask BigQuery small structural questions about the
tables — "is state_district_master unique on state_code?" (no: one row per
district), "does state_code determine state_name?" (yes). Each costs ~0.6 s and
their answers only change when the data does, so they are kept next to the data
profile and tied to its build time: when the profile is rebuilt, the cache is
discarded. Off while a profile is pinned (tests).
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from app.semantic import profile as P

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_data: dict[str, Any] | None = None


def _path() -> Path:
    p = P._path()
    return p.with_name(p.stem + ".probes.json")


def _stamp() -> str | None:
    if P._pinned:
        return None
    prof = P.get_profile()
    built = prof.get("built_at")
    return f"{prof.get('dataset')}@{built}" if built else None


def _load(stamp: str) -> dict[str, Any]:
    global _data
    if _data is None or _data.get("stamp") != stamp:
        try:
            disk = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            disk = {}
        _data = disk if disk.get("stamp") == stamp else {"stamp": stamp, "probes": {}}
    return _data["probes"]


def get(kind: str, key: tuple) -> Any:
    stamp = _stamp()
    if not stamp:
        return None
    with _lock:
        return _load(stamp).get(f"{kind}:{json.dumps(key)}")


def put(kind: str, key: tuple, value: Any) -> None:
    stamp = _stamp()
    if not stamp:
        return
    with _lock:
        _load(stamp)[f"{kind}:{json.dumps(key)}"] = value
        try:
            _path().write_text(json.dumps(_data), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not save probe cache: %s", exc)

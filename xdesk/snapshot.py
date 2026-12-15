"""Last-known-good snapshots, so the page never goes blank when an upstream API fails.

scripts/snapshot.py writes data/snapshots/*.json (committed). When a live view raises an
upstream error, the API serves the snapshot instead, stamped with `snapshot_at` so the page
can say how old it is.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Callable

from .config import ROOT

SNAP_DIR = ROOT / "data" / "snapshots"
log = logging.getLogger(__name__)


def _path(name: str):
    return SNAP_DIR / f"{name}.json"


def save(name: str, data: dict) -> None:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    payload = {**data, "snapshot_at": datetime.now(timezone.utc).isoformat()}
    _path(name).write_text(json.dumps(payload, separators=(",", ":"), default=str))


def load(name: str) -> dict | None:
    try:
        return json.loads(_path(name).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def with_fallback(name: str, live: Callable[[], dict], passthrough: tuple = (KeyError,)) -> dict:
    """Run the live view; on any upstream failure, serve the last snapshot (if there is one)."""
    try:
        return live()
    except passthrough:
        raise
    except Exception as exc:  # noqa: BLE001 - anything upstream: rate limits, timeouts, outages
        snap = load(name)
        if snap is None:
            raise
        log.warning("serving snapshot %s (%s)", name, str(exc)[:200])
        snap["live_error"] = "live data temporarily unavailable"
        return snap

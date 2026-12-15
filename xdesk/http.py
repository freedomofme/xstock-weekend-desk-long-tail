"""Small HTTP helper: JSON GET/POST with a disk cache and polite retries."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx

from .config import SETTINGS

_client = httpx.Client(timeout=20.0, headers={"accept": "application/json", "user-agent": "xstock-weekend-desk/0.1"})


class UpstreamError(RuntimeError):
    pass


def _cache_path(key: str) -> Path:
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return SETTINGS.cache_dir / f"{digest}.json"


def _read_cache(key: str, ttl: float) -> Any | None:
    if ttl <= 0:
        return None
    path = _cache_path(key)
    try:
        if time.time() - path.stat().st_mtime < ttl:
            return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return None


def _write_cache(key: str, value: Any) -> None:
    path = _cache_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value))
    tmp.replace(path)


def request_json(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    headers: dict | None = None,
    ttl: float = 60.0,
    retries: int = 5,
    allow_stale: bool = True,
) -> Any:
    """Fetch JSON, serving from cache when fresh. Header values never enter the cache key."""
    key = json.dumps([method, url, params, body], sort_keys=True, default=str)
    cached = _read_cache(key, ttl)
    if cached is not None:
        return cached
    delay = 2.0
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = _client.request(method, url, params=params, json=body, headers=headers)
            if resp.status_code == 429 or resp.status_code >= 500:
                last = UpstreamError(f"{resp.status_code} from {url}")
                retry_after = resp.headers.get("retry-after")
                wait = max(float(retry_after), delay) if retry_after and retry_after.isdigit() else delay
                time.sleep(min(wait, 30.0))
                delay = min(delay * 2, 30.0)
                continue
            if resp.status_code >= 400:
                raise UpstreamError(f"{resp.status_code} from {url}: {resp.text[:200]}")
            data = resp.json()
            _write_cache(key, data)
            return data
        except httpx.HTTPError as exc:  # network trouble: retry
            last = exc
            time.sleep(delay)
            delay *= 2
    # Serve stale data rather than nothing, if we have any (never for transactions or quotes to sign).
    stale = _read_cache(key, ttl=10 * 365 * 86400) if allow_stale else None
    if stale is not None:
        return stale
    raise UpstreamError(str(last))

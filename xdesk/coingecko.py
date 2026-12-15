"""Coingecko API calls used by the desk. Every market number on screen starts here."""
from __future__ import annotations

from typing import Any

from .config import SETTINGS
from .http import request_json

XSTOCK_CATEGORY = "xstocks-ecosystem"


def _get(path: str, params: dict | None = None, ttl: float = 60.0) -> Any:
    return request_json("GET", f"{SETTINGS.cg_base}{path}", params=params, headers=SETTINGS.cg_headers, ttl=ttl)


def _onchain(path: str, params: dict | None = None, ttl: float = 60.0) -> Any:
    return request_json("GET", f"{SETTINGS.onchain_base}{path}", params=params, headers=SETTINGS.cg_headers, ttl=ttl)


def xstock_markets(per_page: int = 250) -> list[dict]:
    """xStocks ranked by 24h volume: /coins/markets?category=xstocks-ecosystem."""
    return _get(
        "/coins/markets",
        {"vs_currency": "usd", "category": XSTOCK_CATEGORY, "order": "volume_desc", "per_page": per_page, "page": 1},
        ttl=300,
    )


def coin_platforms() -> dict[str, dict[str, str]]:
    """Map coin id -> {chain: contract}.

    Prefers /rwas/issuers/xstocks-ecosystem (one small call listing every xStock with its
    mints); falls back to /coins/list?include_platform=true where the RWA endpoint is not
    available (e.g. the keyless public API).
    """
    try:
        issuer = _get(f"/rwas/issuers/{XSTOCK_CATEGORY}", ttl=86400)
        tokens = issuer.get("tokens") or []
        if tokens:
            return {t["id"]: t.get("platforms") or {} for t in tokens}
    except Exception:  # noqa: BLE001 - fall back to the generic list
        pass
    rows = _get("/coins/list", {"include_platform": "true"}, ttl=86400)
    return {row["id"]: row.get("platforms") or {} for row in rows}


def onchain_token_prices(mints: list[str]) -> dict[str, float]:
    """Onchain USD price per raw token: /onchain/simple/networks/solana/token_price/{addresses}.

    This is the price Solana pools trade at. It differs from /coins/markets, which blends
    centralised venues that quote xStocks per share (multiplier already applied).
    """
    out: dict[str, float] = {}
    for i in range(0, len(mints), 30):
        chunk = mints[i : i + 30]
        data = _onchain(f"/simple/networks/solana/token_price/{','.join(chunk)}", ttl=60)
        prices = data.get("data", {}).get("attributes", {}).get("token_prices", {}) or {}
        for addr, px in prices.items():
            if px is not None:
                # Keys come back lower-cased on some plans; map them back to the original mint.
                match = next((m for m in chunk if m.lower() == addr.lower()), addr)
                out[match] = float(px)
    return out


def token_pools(mint: str) -> list[dict]:
    """Top Solana pools for a token: /onchain/networks/solana/tokens/{mint}/pools."""
    data = _onchain(f"/networks/solana/tokens/{mint}/pools", {"page": 1}, ttl=180)
    return data.get("data", [])


def pool_ohlcv(pool: str, timeframe: str = "hour", before_timestamp: int | None = None, limit: int = 1000) -> list[list[float]]:
    """Pool OHLCV in USD for the pool's base token, newest first.

    /onchain/networks/solana/pools/{pool}/ohlcv/{timeframe}
    Historical pages (before_timestamp set) never change, so they are cached for a week.
    """
    params: dict[str, Any] = {"aggregate": 1, "limit": limit, "currency": "usd", "token": "base"}
    ttl = 300.0
    if before_timestamp:
        params["before_timestamp"] = int(before_timestamp)
        ttl = 7 * 86400
    data = _onchain(f"/networks/solana/pools/{pool}/ohlcv/{timeframe}", params, ttl=ttl)
    return data.get("data", {}).get("attributes", {}).get("ohlcv_list", [])


def top_holders(mint: str, holders: int = 20) -> list[dict]:
    """Largest holders: /onchain/networks/solana/tokens/{mint}/top_holders (Analyst plan and up)."""
    data = _onchain(f"/networks/solana/tokens/{mint}/top_holders", {"holders": str(holders)}, ttl=3600)
    return data.get("data", {}).get("attributes", {}).get("holders", []) or []


def pool_trades(pool: str) -> list[dict]:
    """Recent trades in a pool: /onchain/networks/solana/pools/{pool}/trades."""
    data = _onchain(f"/networks/solana/pools/{pool}/trades", ttl=60)
    return data.get("data", [])

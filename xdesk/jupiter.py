"""Executable prices from Jupiter's quote API (read-only: nothing is signed or sent)."""
from __future__ import annotations

from dataclasses import dataclass

from .config import SETTINGS
from .http import request_json

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDC_DECIMALS = 6


@dataclass
class Quote:
    side: str  # "sell" (xStock -> USDC) or "buy" (USDC -> xStock)
    usd_size: float
    tokens: float  # raw-unit tokens (before multiplier)
    usdc: float
    price_per_token: float  # USDC per raw-unit token
    price_impact_pct: float
    route: list[str]


def quote(mint: str, decimals: int, side: str, usd_size: float, ref_price_per_token: float) -> Quote | None:
    """Quote selling or buying roughly `usd_size` dollars of a token for USDC."""
    if ref_price_per_token <= 0:
        return None
    if side == "sell":
        tokens = usd_size / ref_price_per_token
        params = {"inputMint": mint, "outputMint": USDC_MINT, "amount": int(tokens * 10**decimals)}
    else:
        params = {"inputMint": USDC_MINT, "outputMint": mint, "amount": int(usd_size * 10**USDC_DECIMALS)}
    params.update({"slippageBps": 100, "swapMode": "ExactIn"})
    data = request_json("GET", f"{SETTINGS.jupiter_base}/quote", params=params, ttl=45)
    if not data or "outAmount" not in data:
        return None
    in_amt, out_amt = int(data["inAmount"]), int(data["outAmount"])
    if side == "sell":
        tok, usdc = in_amt / 10**decimals, out_amt / 10**USDC_DECIMALS
    else:
        usdc, tok = in_amt / 10**USDC_DECIMALS, out_amt / 10**decimals
    if tok <= 0:
        return None
    labels = [leg["swapInfo"].get("label", "?") for leg in data.get("routePlan", [])]
    return Quote(side, usd_size, tok, usdc, usdc / tok, float(data.get("priceImpactPct") or 0) * 100, labels)

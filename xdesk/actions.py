"""Solana Actions (Blinks): a shareable "weekend check" card with sell buttons.

GET  /api/actions/check/{symbol}            -> card: fair value, move since close, exit cost
POST /api/actions/check/{symbol}?pct=25     -> unsigned swap transaction (xStock -> USDC) for
                                               the wallet in the body to review and sign.
Spec: https://solana.com/docs/advanced/actions
The server never holds keys and never sends anything: the user's wallet signs or rejects.
"""
from __future__ import annotations

from . import analytics, jupiter, reference, service, solana_rpc
from .config import SETTINGS
from .http import request_json

SELL_STEPS = (25, 50, 100)
ACTION_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,PUT,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, Content-Encoding, Accept-Encoding, X-Action-Version, X-Blockchain-Ids",
    "Access-Control-Expose-Headers": "X-Action-Version, X-Blockchain-Ids",
    "X-Action-Version": "2.4",
    "X-Blockchain-Ids": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
}


class ActionError(ValueError):
    pass


def _cost_words(cost: float) -> str:
    bp = cost * 1e4
    return f"{bp:.0f} bp worse than" if bp >= 0 else f"{-bp:.0f} bp better than"


def _find(symbol: str) -> dict:
    for a in service.universe():
        if a["symbol"].upper() == symbol.upper():
            return a
    raise ActionError(f"unknown token {symbol}")


def card(symbol: str, base_url: str) -> dict:
    a = _find(symbol)
    mi = solana_rpc.get_mints([a["mint"]])[a["mint"]]
    clock = reference.session_clock()
    lines = []
    if a["underlying"] and a["price"]:
        ref = service._reference_snapshot(a["underlying"], clock)
        if ref.get("available"):
            basis = ref["basis_price"]
            p = analytics.premium(a["price"], basis, mi.current_multiplier)
            what = {"live": "vs the live share price", "extended": "vs the pre/after-market share price"}.get(ref["basis_kind"], f"vs the {ref['last_close_session']} close")
            lines.append(f"Token {p['adjusted'] * 100:+.2f}% {what} (fair value ${p['fair_per_token']:.2f}/token, {mi.current_multiplier:.5f} shares per token).")
    q = jupiter.quote(a["mint"], mi.decimals, "sell", 10_000, a["price"] or 0) if a["price"] else None
    if q:
        cost = analytics.execution_cost("sell", q.price_per_token, a["price"])
        lines.append(f"Selling $10k right now: {_cost_words(cost)} the onchain mid.")
    if mi.issuer_controls():
        lines.append("Issuer can " + "; ".join(mi.issuer_controls()) + ".")
    status = "open" if clock["is_open"] else ("closed for the weekend/holiday" if clock["long_break"] else "closed overnight")
    href = f"{base_url}/api/actions/check/{a['symbol']}"
    return {
        "type": "action",
        "icon": a.get("image") or f"{base_url}/static/brand/coingecko-api-on-light.svg",
        "title": f"{a['symbol']} weekend check · NYSE {status}",
        "description": " ".join(lines) + " Data: Coingecko API, Jupiter, Solana.",
        "label": "Sell",
        "links": {
            "actions": [
                {"type": "transaction", "label": f"Sell {p}% to USDC", "href": f"{href}?pct={p}"} for p in SELL_STEPS
            ]
        },
    }


def build_sell(symbol: str, account: str, pct: int) -> dict:
    """Unsigned Jupiter swap selling pct% of the wallet's xStock balance for USDC."""
    if pct not in SELL_STEPS:
        raise ActionError("pct must be 25, 50 or 100")
    a = _find(symbol)
    # Jupiter spends from the associated token account, so size the sale from that balance.
    bal = solana_rpc.ata_balance(account, a["mint"])
    if not bal or bal[0] <= 0:
        raise ActionError(f"this wallet holds no {a['symbol']} in its main token account")
    h = solana_rpc.Holding(a["mint"], bal[0], bal[1])
    raw = h.raw_amount * pct // 100
    params = {
        "inputMint": a["mint"],
        "outputMint": jupiter.USDC_MINT,
        "amount": raw,
        "slippageBps": 100,
        "swapMode": "ExactIn",
    }
    quote = request_json("GET", f"{SETTINGS.jupiter_base}/quote", params=params, ttl=0, allow_stale=False)
    if "outAmount" not in quote:
        raise ActionError("no route for this size right now")
    swap = request_json(
        "POST",
        f"{SETTINGS.jupiter_base}/swap",
        body={
            "quoteResponse": quote,
            "userPublicKey": account,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": True,
            "prioritizationFeeLamports": "auto",
        },
        ttl=0,
        allow_stale=False,
    )
    tx = swap.get("swapTransaction")
    if not tx:
        raise ActionError("could not build the transaction")
    tokens = raw / 10**h.decimals
    usdc = int(quote["outAmount"]) / 10**jupiter.USDC_DECIMALS
    fair_note = ""
    if a["price"]:
        cost = analytics.execution_cost("sell", usdc / tokens, a["price"])
        fair_note = f" ({_cost_words(cost)} the onchain mid)"
    return {
        "type": "transaction",
        "transaction": tx,
        "message": f"Sell {tokens:.4f} {a['symbol']} for about {usdc:,.2f} USDC{fair_note}. Minimum after 1% slippage: {int(quote['otherAmountThreshold']) / 1e6:,.2f} USDC. Review in your wallet before signing.",
    }


def actions_json() -> dict:
    return {"rules": [{"pathPattern": "/api/actions/**", "apiPath": "/api/actions/**"}]}

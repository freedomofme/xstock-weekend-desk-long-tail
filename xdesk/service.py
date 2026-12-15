"""Glue: combine Coingecko, Solana, Jupiter and reference prices into the desk's views."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

import pandas as pd

from . import analytics, coingecko, jupiter, reference, solana_rpc
from .config import SETTINGS
from .http import UpstreamError

log = logging.getLogger(__name__)

QUOTE_SIZES = [1_000, 10_000, 50_000]
XSTOCKS_LAUNCH = pd.Timestamp("2025-06-30", tz="UTC")


def json_safe(obj):
    """Replace NaN/inf with None so the browser gets valid JSON."""
    import math

    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    return obj


# ---------------------------------------------------------------- universe

def universe(ids: list[str] | None = None) -> list[dict]:
    """xStocks with a Solana mint, ranked by 24h volume, capped at MAX_ASSETS (plus split laggards).
    With `ids`, exactly those xStocks (a fixed set, so published numbers can be reproduced)."""
    markets = coingecko.xstock_markets()
    platforms = coingecko.coin_platforms()
    rows = []
    for m in markets:
        mint = platforms.get(m["id"], {}).get("solana")
        if not mint:
            continue
        rows.append(
            {
                "id": m["id"],
                "symbol": m["symbol"].upper(),
                "name": m["name"],
                "image": m.get("image"),
                "mint": mint,
                "price": m.get("current_price"),
                "volume_24h": m.get("total_volume"),
                "change_24h": m.get("price_change_percentage_24h"),
                "underlying": reference.underlying_for(m["symbol"], m["name"]),
                "last_updated": m.get("last_updated"),
            }
        )
    # Wrapped duplicates and private companies stay listed but sink to the bottom.
    rows.sort(key=lambda r: (r["underlying"] is None, -(r["volume_24h"] or 0)))
    if ids is not None:
        rows, rest = [r for r in rows if r["id"] in ids], []
        top = rows
    else:
        top, rest = rows[: SETTINGS.max_assets], rows[SETTINGS.max_assets :]
    # Also keep any listed xStock whose stored multiplier field is badly out of date (a split the
    # field has not caught up with): the case naive tools get most wrong, whatever its volume.
    try:
        mints = solana_rpc.get_mints([r["mint"] for r in rest if r["underlying"]])
        split = [r for r in rest if r["mint"] in mints
                 and abs(mints[r["mint"]].current_multiplier / mints[r["mint"]].multiplier - 1) > 0.10]
    except Exception as exc:  # noqa: BLE001 - optional extra; the top list still works
        log.warning("split scan failed: %s", exc)
        split = []
    for r in split:
        r["included_for"] = "split"
    rows = top + split
    # Price per raw token from Solana pools. /coins/markets blends centralised venues that
    # quote per share (multiplier already applied), so it is kept only for comparison.
    onchain = coingecko.onchain_token_prices([r["mint"] for r in rows])
    for r in rows:
        r["aggregate_price"] = r.pop("price")
        r["price"] = onchain.get(r["mint"])
    # A split-tagged extra with no onchain price adds nothing to show.
    return [r for r in rows if r.get("included_for") != "split" or r["price"]]


def _basis(last_trade, last_trade_at, last_close, clock) -> dict:
    """The share price to compare the token with: a trade from the last 30 minutes
    (regular or pre/after-market) if there is one, else the last official close."""
    fresh = False
    if last_trade is not None and last_trade_at:
        age = (pd.Timestamp(clock["now"]) - pd.Timestamp(last_trade_at)).total_seconds()
        fresh = 0 <= age < 1800
    if fresh:
        return {"basis_price": last_trade, "basis_kind": "live" if clock["is_open"] else "extended"}
    return {"basis_price": last_close, "basis_kind": "close"}


def _reference_snapshot(ticker: str, clock: dict) -> dict:
    daily = reference.daily_bars(ticker)
    if daily.empty:
        return {"ticker": ticker, "available": False}
    last_session = clock["last_close_session"]
    sessions = [d for d in daily.index if str(d) <= last_session] if last_session else list(daily.index)
    close_day = sessions[-1] if sessions else daily.index[-1]
    recent = reference.recent_prices(ticker)
    last_trade = float(recent.iloc[-1]) if len(recent) else None
    last_trade_at = recent.index[-1].isoformat() if len(recent) else None
    return {
        "ticker": ticker,
        "available": True,
        "last_close": float(daily.loc[close_day, "Close"]),
        "last_close_session": str(close_day),
        "last_trade": last_trade,
        "last_trade_at": last_trade_at,
        **_basis(last_trade, last_trade_at, float(daily.loc[close_day, "Close"]), clock),
    }


def overview() -> dict:
    clock = reference.session_clock()
    assets = universe()
    mints = solana_rpc.get_mints([a["mint"] for a in assets])
    now = datetime.now(timezone.utc)
    out = []
    for a in assets:
        mi = mints.get(a["mint"])
        row = dict(a)
        row["multiplier"] = mi.current_multiplier if mi else None
        row["multiplier_change"] = _multiplier_change(mi, now)
        # Stored field still on the pre-split value (in force > 10% away): tagged whatever the volume.
        mc = row["multiplier_change"]
        row["split_lag"] = bool(mc and not mc["pending"] and abs(mc["change"]) > 0.10)
        row["issuer_controls"] = mi.issuer_controls() if mi else []
        if a["underlying"] and mi and a["price"]:
            ref = _reference_snapshot(a["underlying"], clock)
            row["reference"] = ref
            if ref.get("available"):
                basis = ref["basis_price"]
                p = analytics.premium(a["price"], basis, mi.current_multiplier)
                row["premium"] = p
                row["move_since_close"] = (
                    analytics.premium(a["price"], ref["last_close"], mi.current_multiplier)["adjusted"] if not clock["is_open"] else None
                )
        out.append(row)
    return {"clock": clock, "assets": out, "generated_at": now.isoformat()}


def _multiplier_change(mi: solana_rpc.MintInfo | None, now: datetime) -> dict | None:
    if not mi or mi.new_multiplier is None or mi.new_multiplier_at is None:
        return None
    if abs(mi.new_multiplier - mi.multiplier) < 1e-12:
        return None
    # `multiplier` is the stored (previous) value; `new_multiplier` applies from its timestamp.
    return {
        "from": mi.multiplier,
        "to": mi.new_multiplier,
        "at": mi.new_multiplier_at.isoformat(),
        "pending": mi.new_multiplier_at > now,
        "change": mi.new_multiplier / mi.multiplier - 1,
    }


# ---------------------------------------------------------------- one asset

def _asset(asset_id: str) -> dict:
    for a in universe():
        if a["id"] == asset_id:
            return a
    raise KeyError(asset_id)


def pools_view(mint: str) -> dict:
    pools = coingecko.token_pools(mint)
    rows = []
    for p in pools:
        attr = p["attributes"]
        base_id = p["relationships"]["base_token"]["data"]["id"]
        is_base = base_id.endswith(mint)
        price = float(attr["base_token_price_usd"] if is_base else attr["quote_token_price_usd"])
        rows.append(
            {
                "address": attr["address"],
                "name": attr["name"],
                "dex": p["relationships"]["dex"]["data"]["id"],
                "price": price,
                "reserve_usd": float(attr.get("reserve_in_usd") or 0),
                "volume_24h": float((attr.get("volume_usd") or {}).get("h24") or 0),
                "token_is_base": is_base,
                "created": attr.get("pool_created_at"),
            }
        )
    rows.sort(key=lambda r: -r["reserve_usd"])
    disp = analytics.pool_dispersion([(r["price"], r["reserve_usd"], r["volume_24h"]) for r in rows])
    return {"pools": rows, "dispersion": disp}


def quotes_view(mint: str, decimals: int, ref_per_token: float, fair_per_token: float | None) -> list[dict]:
    """Jupiter quotes at several sizes; cost measured against fair value when we have it."""
    out = []
    for side in ("sell", "buy"):
        for size in QUOTE_SIZES:
            try:
                q = jupiter.quote(mint, decimals, side, size, ref_per_token)
            except Exception as exc:  # noqa: BLE001 - one failed quote should not sink the page
                log.warning("quote failed %s %s %s: %s", mint, side, size, exc)
                q = None
            if not q:
                out.append({"side": side, "usd_size": size, "available": False})
                continue
            vs_mid = analytics.execution_cost(side, q.price_per_token, ref_per_token)
            vs_fair = analytics.execution_cost(side, q.price_per_token, fair_per_token) if fair_per_token else None
            out.append(
                {
                    "side": side,
                    "usd_size": size,
                    "available": True,
                    "price_per_token": q.price_per_token,
                    "cost_vs_onchain_mid": vs_mid,
                    "cost_vs_fair": vs_fair,
                    "route": q.route,
                }
            )
    return out


def token_hourly(pool: str, since: pd.Timestamp = XSTOCKS_LAUNCH, max_pages: int = 16) -> pd.Series:
    """Hourly closes of the pool's base token, indexed by bar END time (UTC)."""
    bars: list[list[float]] = []
    before = None
    for _ in range(max_pages):
        try:
            page = coingecko.pool_ohlcv(pool, "hour", before_timestamp=before)
        except UpstreamError as exc:
            # Plans without deep history (public API: 180 days) answer 401 past their limit.
            if bars and " 401 " in f" {exc} ":
                log.info("history limit reached for %s: %s", pool, str(exc)[:120])
                break
            raise
        if not page:
            break
        bars.extend(page)
        oldest = min(b[0] for b in page)
        if oldest <= since.timestamp() or len(page) < 50:
            break
        before = int(oldest)
    if not bars:
        return pd.Series(dtype=float)
    df = pd.DataFrame(bars, columns=["t", "o", "h", "l", "c", "v"]).drop_duplicates("t").sort_values("t")
    idx = pd.to_datetime(df["t"], unit="s", utc=True) + pd.Timedelta(hours=1)
    return pd.Series(df["c"].to_numpy(float), index=idx)


MIN_POOL_VOLUME = 5_000  # 24h USD: a deep pool nobody trades in holds a stale price


def _main_pool(pools: list[dict]) -> dict | None:
    """The deepest actively traded pool quoting the token (USDC pairs first)."""
    live = [p for p in pools if p["token_is_base"] and p["volume_24h"] >= MIN_POOL_VOLUME]
    usdc = [p for p in live if p["name"].upper().endswith("/ USDC")]
    cands = usdc or live
    return max(cands, key=lambda p: p["reserve_usd"]) if cands else None


def _history_pool(pools: list[dict]) -> dict | None:
    """For history, the deepest pool quoting the token (USDC first), whether or not it trades today."""
    usdc = [p for p in pools if p["token_is_base"] and p["name"].upper().endswith("/ USDC")]
    cands = usdc or [p for p in pools if p["token_is_base"]]
    return max(cands, key=lambda p: p["reserve_usd"]) if cands else None


def calibration_view(asset_id: str, mint: str, ticker: str, pools: list[dict]) -> dict:
    """Weekend history for one asset, cached on disk for 6 hours."""
    path = SETTINGS.cache_dir / f"calib_{asset_id}.json"
    try:
        if time.time() - path.stat().st_mtime < 6 * 3600:
            return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    pool = _history_pool(pools)
    if not pool:
        return {"available": False, "reason": "no pool with price history"}
    # The deepest pool is often not the oldest. Stitch the three deepest USDC pools and take
    # the median price each hour: longer history, and one pool's bad print cannot dominate.
    usdc = [p for p in pools if p["token_is_base"] and p["name"].upper().endswith("/ USDC")]
    sources = sorted(usdc or [pool], key=lambda p: -p["reserve_usd"])[:3]
    parts = [token_hourly(p["address"]) for p in sources]
    parts = [s for s in parts if not s.empty]
    if not parts:
        return {"available": False, "reason": "no OHLCV history"}
    series = pd.concat(parts).groupby(level=0).median().sort_index()
    daily = reference.daily_bars(ticker)
    sessions = reference.nyse_sessions(series.index[0].date(), datetime.now(timezone.utc).date())
    breaks = analytics.build_breaks(series, daily, sessions, split_days=reference.split_days(ticker))
    cals = {cp: analytics.calibrate(breaks, cp).to_dict() for cp in analytics.CHECKPOINTS}
    waits = {cp: analytics.wait_stats(breaks, cp) for cp in analytics.CHECKPOINTS}
    replays = {cp: analytics.replay_last(breaks, cp) for cp in ("eve", "open-1h")}
    result = {
        "available": True,
        "pool": {"address": pool["address"], "name": pool["name"], "dex": pool["dex"]},
        "sources": [{"address": p["address"], "name": p["name"], "dex": p["dex"]} for p in sources],
        "history_from": series.index[0].isoformat(),
        "history_to": series.index[-1].isoformat(),
        "checkpoints": analytics.CHECKPOINTS,
        "calibration": cals,
        "wait": waits,
        "replay": replays,
        "breaks": breaks.round(6).to_dict(orient="records"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result))
    return result


def asset_view(asset_id: str) -> dict:
    a = _asset(asset_id)
    clock = reference.session_clock()
    mi = solana_rpc.get_mints([a["mint"]]).get(a["mint"])
    if not mi:
        raise KeyError(f"{asset_id}: not a Token-2022 mint")
    pv = pools_view(a["mint"])
    main = _main_pool(pv["pools"])
    onchain_mid = main["price"] if main else a["price"]
    ref = _reference_snapshot(a["underlying"], clock) if a["underlying"] else {"available": False}
    fair = None
    prem = None
    if ref.get("available"):
        basis = ref["basis_price"]
        prem = analytics.premium(onchain_mid, basis, mi.current_multiplier)
        if abs(mi.current_multiplier - mi.multiplier) > 1e-12:
            # What a tool reading only the stored `multiplier` field would report.
            prem["stored_field"] = analytics.premium(onchain_mid, basis, mi.multiplier)["adjusted"]
            prem["stored_multiplier"] = mi.multiplier
        fair = prem["fair_per_token"]
    view = {
        "asset": a,
        "clock": clock,
        "mint": {
            "address": mi.mint,
            "symbol": mi.symbol,
            "decimals": mi.decimals,
            "multiplier": mi.current_multiplier,
            "multiplier_change": _multiplier_change(mi, datetime.now(timezone.utc)),
            "supply_tokens": mi.supply_raw / 10**mi.decimals,
            "supply_shares": mi.supply_shares,
            "issuer_controls": mi.issuer_controls(),
            "extensions": mi.extensions,
        },
        "onchain_mid": onchain_mid,
        "reference": ref,
        "premium": prem,
        "pools": pv,
        "quotes": quotes_view(a["mint"], mi.decimals, onchain_mid, fair),
        "holders": holders_view(a["mint"], mi, {p["address"] for p in pv["pools"]}),
    }
    if ref.get("available"):
        try:
            cal = calibration_view(asset_id, a["mint"], a["underlying"], pv["pools"])
        except Exception as exc:  # noqa: BLE001 - history is optional; the rest of the page still works
            log.warning("calibration failed for %s: %s", asset_id, exc)
            cal = {"available": False, "reason": "price history is temporarily unavailable (rate limited); try again in a minute"}
        view["calibration"] = cal
        if not clock["is_open"] and clock["long_break"] and cal.get("available"):
            move = analytics.premium(onchain_mid, ref["last_close"], mi.current_multiplier)["adjusted"]
            # Measure the live move the same way history does: token now vs token at the close.
            token_at_close = _token_at(cal, main, clock) if main else None
            if token_at_close:
                move = onchain_mid / token_at_close - 1
            cp = _current_checkpoint(clock)
            c = analytics.Calibration(**{**cal["calibration"][cp], "hit_ci": tuple(cal["calibration"][cp]["hit_ci"]) if cal["calibration"][cp]["hit_ci"] else None})
            view["projection"] = {
                "checkpoint": cp,
                "move_since_close": move,
                "token_at_close": token_at_close,
                **(analytics.project_open(move, c, ref["last_close"]) or {}),
            }
            # History for the same situation: same checkpoint, a move of the same sign and size.
            w = cal.get("wait", {}).get(cp, {})
            key = "after_drop" if move <= -w.get("threshold", 0.01) else "after_rise" if move >= w.get("threshold", 0.01) else "all"
            view["projection"]["history"] = {"bucket": key, **w.get(key, {"n": 0})}
            # The largest move seen at this checkpoint in usable history: beyond it the fit extrapolates.
            seen = [abs(b[cp]) for b in cal.get("breaks", []) if not b.get("excluded") and b.get(cp) is not None]
            view["projection"]["max_abs_move_seen"] = max(seen) if seen else None
    return view


def holders_view(mint: str, mi: solana_rpc.MintInfo, pool_addresses: set[str]) -> dict:
    """Who holds the float: issuer-linked addresses, liquidity pools, and everyone else."""
    try:
        rows = coingecko.top_holders(mint, 20)
    except Exception as exc:  # noqa: BLE001 - optional panel (needs an Analyst-or-higher key)
        log.info("top holders unavailable for %s: %s", mint, exc)
        return {"available": False}
    out = []
    for h in rows:
        addr = h.get("address", "")
        pct = float(h.get("percentage") or 0) / 100
        kind = "issuer" if addr in mi.issuer_addresses else "pool" if (addr in pool_addresses or (h.get("label") or "").upper() == "LP") else "holder"
        out.append({"address": addr, "share": pct, "kind": kind})
    others = [r for r in out if r["kind"] == "holder"]
    return {
        "available": True,
        "top": out[:10],
        "issuer_share": sum(r["share"] for r in out if r["kind"] == "issuer"),
        "pool_share": sum(r["share"] for r in out if r["kind"] == "pool"),
        "largest_other": others[0]["share"] if others else None,
        "top10_other": sum(r["share"] for r in others[:10]),
    }


def _token_at(cal: dict, main: dict, clock: dict) -> float | None:
    if not clock.get("last_close"):
        return None
    series = token_hourly(main["address"], since=pd.Timestamp(clock["last_close"]) - pd.Timedelta(days=2), max_pages=1)
    if series.empty:
        return None
    return analytics._asof(series, pd.Timestamp(clock["last_close"]))


def _current_checkpoint(clock: dict) -> str:
    """The latest checkpoint we have already passed in this break, so history is comparable."""
    now = pd.Timestamp(clock["now"])
    last_close, next_open = pd.Timestamp(clock["last_close"]), pd.Timestamp(clock["next_open"])
    passed = [cp for cp in analytics.CHECKPOINTS if analytics.checkpoint_time(cp, last_close, next_open) <= now]
    return passed[-1] if passed else "close+24h"


# ---------------------------------------------------------------- wallet

def wallet_view(owner: str) -> dict:
    assets = {a["mint"]: a for a in universe()}
    holdings = [h for h in solana_rpc.wallet_token2022_holdings(owner) if h.mint in assets]
    clock = reference.session_clock()
    mints = solana_rpc.get_mints([h.mint for h in holdings]) if holdings else {}
    positions = []
    for h in holdings:
        a, mi = assets[h.mint], mints.get(h.mint)
        if not mi:
            continue
        shares = h.tokens * mi.current_multiplier
        value_now = h.tokens * (a["price"] or 0)
        pos = {
            "id": a["id"],
            "symbol": a["symbol"],
            "tokens": h.tokens,
            "multiplier": mi.current_multiplier,
            "shares": shares,
            "value_now": value_now,
            "issuer_controls": mi.issuer_controls(),
        }
        if a["underlying"]:
            ref = _reference_snapshot(a["underlying"], clock)
            if ref.get("available"):
                live = clock["is_open"] and ref.get("last_trade")
                px = ref["last_trade"] if live else ref["last_close"]
                pos["reference_basis"] = "share price now" if live else "last close"
                pos["value_at_reference"] = shares * px
                pos["vs_reference"] = value_now / pos["value_at_reference"] - 1 if pos["value_at_reference"] else None
        q = jupiter.quote(h.mint, h.decimals, "sell", value_now, a["price"] or 0) if value_now > 0 else None
        if q:
            pos["exit_now_usdc"] = q.usdc * (h.tokens / q.tokens) if q.tokens else None
            pos["exit_cost"] = 1 - pos["exit_now_usdc"] / value_now if pos.get("exit_now_usdc") else None
        positions.append(pos)
    total = sum(p["value_now"] for p in positions)
    return {"owner": owner, "clock": clock, "positions": positions, "total_value_now": total}

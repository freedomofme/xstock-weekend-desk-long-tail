"""Reference prices for the underlying US listings, and the NYSE session clock.

Coingecko supplies every onchain number; the listed share's own price comes from
Yahoo Finance via yfinance, which the hackathon rules allow ("other APIs are welcome").
"""
from __future__ import annotations

import io
import os
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import pandas_market_calendars as mcal
import yfinance as yf

from .config import SETTINGS

NY = "America/New_York"
_NYSE = mcal.get_calendar("NYSE")

# xStock symbol -> Yahoo ticker, where simply dropping the trailing "x" is wrong.
SYMBOL_OVERRIDES = {"BRK.BX": "BRK-B"}
# Private companies: tokens exist, but there is no listed share to compare against.
NO_REFERENCE = {"ANTX", "SPCXX", "OPENAIX"}


def underlying_for(xstock_symbol: str, name: str = "") -> str | None:
    sym = xstock_symbol.upper()
    if name.lower().startswith("wrapped"):
        return None  # wrapped copies of an xStock; the original is listed already
    if sym in NO_REFERENCE:
        return None
    if sym in SYMBOL_OVERRIDES:
        return SYMBOL_OVERRIDES[sym]
    if not sym.endswith("X") or len(sym) < 2:
        return None
    return sym[:-1].replace(".", "-")


def _cached_frame(key: str, ttl: float, build) -> pd.DataFrame:
    path = SETTINGS.cache_dir / f"yf_{key}.json"
    try:
        if time.time() - path.stat().st_mtime < ttl:
            return pd.read_json(io.StringIO(path.read_text()), orient="split")
    except (FileNotFoundError, ValueError):
        pass
    df = build()
    if df is not None and not df.empty:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(df.to_json(orient="split", date_format="iso"))
    return df


def _flatten(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
    return df


def daily_bars(ticker: str, period: str = "2y") -> pd.DataFrame:
    """Unadjusted daily Open/Close, indexed by session date (date objects)."""

    def build():
        raw = yf.download(ticker, period=period, interval="1d", auto_adjust=False, progress=False, threads=False)
        if raw is None or raw.empty:
            return pd.DataFrame()
        df = _flatten(raw)[["Open", "Close"]].dropna()
        df.index = pd.to_datetime(df.index).date
        df.index.name = "session"
        return df

    df = _cached_frame(f"daily_{ticker}_{period}", 3600, build)
    if not df.empty:
        df.index = pd.to_datetime(df.index).date
    return df


def split_days(ticker: str) -> set:
    """Session dates on which the share split (Yahoo Finance), for excluding those breaks."""
    try:
        splits = yf.Ticker(ticker).splits
    except Exception:  # noqa: BLE001 - no split data means no exclusions
        return set()
    return {pd.Timestamp(d).date() for d in splits.index} if splits is not None else set()


def recent_prices(ticker: str) -> pd.Series:
    """5-minute closes for the last 5 days, extended hours included, UTC index."""

    def build():
        raw = yf.download(ticker, period="5d", interval="5m", prepost=True, auto_adjust=False, progress=False, threads=False)
        if raw is None or raw.empty:
            return pd.DataFrame()
        df = _flatten(raw)[["Close"]].dropna()
        df.index = pd.to_datetime(df.index, utc=True)
        return df

    df = _cached_frame(f"recent_{ticker}", 120, build)
    if df.empty:
        return pd.Series(dtype=float)
    s = df["Close"]
    s.index = pd.to_datetime(s.index, utc=True)
    return s


def session_clock(now: datetime | None = None) -> dict:
    """Where we are in the NYSE week: open/closed, last close, next open.

    XDESK_CLOCK_AT (ISO time, dev only) pins the session clock, e.g. to a Sunday, so the weekend
    view can be tested on a weekday. Prices stay live; the page labels the clock as pinned.
    """
    pinned = os.getenv("XDESK_CLOCK_AT")
    if now is None and pinned:
        now = pd.Timestamp(pinned).tz_convert("UTC").to_pydatetime()
    now = now or datetime.now(timezone.utc)
    sched = _NYSE.schedule(start_date=(now - timedelta(days=10)).date(), end_date=(now + timedelta(days=10)).date())
    opens = sched["market_open"].dt.tz_convert("UTC")
    closes = sched["market_close"].dt.tz_convert("UTC")
    ts = pd.Timestamp(now)
    is_open = bool(((opens <= ts) & (ts < closes)).any())
    past_closes = closes[closes <= ts]
    future_opens = opens[opens > ts]
    last_close = past_closes.iloc[-1] if len(past_closes) else None
    next_open = future_opens.iloc[0] if len(future_opens) else None
    hours_shut = (next_open - last_close).total_seconds() / 3600 if (last_close is not None and next_open is not None) else 0
    return {
        "now": ts.isoformat(),
        "is_open": is_open,
        "last_close": last_close.isoformat() if last_close is not None else None,
        "last_close_session": str(past_closes.index[-1].date()) if len(past_closes) else None,
        "next_open": next_open.isoformat() if next_open is not None else None,
        "next_open_session": str(future_opens.index[0].date()) if len(future_opens) else None,
        # A "long break" is a weekend or holiday: more than a normal overnight gap.
        "long_break": (not is_open) and hours_shut > 30,
        "hours_closed_total": round(hours_shut, 1),
        "pinned": bool(pinned),
    }


def nyse_sessions(start, end) -> pd.DataFrame:
    """NYSE sessions with UTC open/close timestamps, indexed by session date."""
    sched = _NYSE.schedule(start_date=start, end_date=end)
    out = pd.DataFrame(
        {
            "open": sched["market_open"].dt.tz_convert("UTC"),
            "close": sched["market_close"].dt.tz_convert("UTC"),
        }
    )
    out.index = pd.to_datetime(out.index).date
    return out

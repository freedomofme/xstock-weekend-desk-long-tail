"""Pure calculations: premium, execution cost, and the weekend-gap calibration.

Nothing here does I/O, so every number can be unit-tested.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from datetime import timedelta

import numpy as np
import pandas as pd


# ---------------------------------------------------------------- premium

def premium(token_price: float, ref_price: float, multiplier: float) -> dict:
    """Premium of the token over the listed share.

    Onchain prices are per raw token, and one raw token stands for `multiplier`
    shares. Comparing the raw price with one share's price (the naive way)
    shows reinvested dividends as a fake premium.
    """
    if not (token_price > 0 and ref_price > 0 and multiplier > 0):
        return {"naive": None, "adjusted": None, "fair_per_token": None}
    fair = ref_price * multiplier
    return {
        "naive": token_price / ref_price - 1,
        "adjusted": token_price / fair - 1,
        "fair_per_token": fair,
    }


def execution_cost(side: str, quoted_per_token: float, fair_per_token: float) -> float | None:
    """Cost of a fill against fair value, as a fraction (positive = you pay)."""
    if not (quoted_per_token > 0 and fair_per_token > 0):
        return None
    if side == "sell":
        return 1 - quoted_per_token / fair_per_token
    return quoted_per_token / fair_per_token - 1


def pool_dispersion(
    pools: list[tuple[float, float, float]], min_reserve: float = 50_000, min_volume: float = 25_000
) -> dict:
    """Spread of prices across pools that are both deep and actually trading.

    pools: (price, reserve_usd, volume_24h). A deep pool that nobody trades can sit on a
    stale price, so it is reported separately instead of widening the spread.
    """
    live = [p for p, r, v in pools if p > 0 and r >= min_reserve and v >= min_volume]
    stale = [p for p, r, v in pools if p > 0 and r >= min_reserve and v < min_volume]
    out: dict = {"pools": len(live), "spread": None, "stale_pools": len(stale)}
    if len(live) >= 2:
        med = float(np.median(live))
        out.update(spread=(max(live) - min(live)) / med, low=min(live), high=max(live))
        far = [p for p in stale if abs(p / med - 1) > 0.01]
        out["stale_far"] = len(far)
    return out


# ---------------------------------------------------------------- weekend calibration

CHECKPOINTS = {
    "close+24h": "24 hours after the last close",
    "eve": "22:00 UTC the evening before the open (before CME futures trade)",
    "open-1h": "1 hour before the open (pre-market is trading)",
}


def checkpoint_time(name: str, last_close: pd.Timestamp, next_open: pd.Timestamp) -> pd.Timestamp:
    if name == "close+24h":
        return last_close + timedelta(hours=24)
    if name == "eve":
        day = next_open.normalize()  # 00:00 UTC of the opening day
        return day - timedelta(hours=2)
    if name == "open-1h":
        return next_open - timedelta(hours=1)
    raise ValueError(name)


def build_breaks(
    token_close: pd.Series,
    daily: pd.DataFrame,
    sessions: pd.DataFrame,
    min_hours: float = 30.0,
    max_basis: float = 0.05,
    split_days: set | None = None,
) -> pd.DataFrame:
    """One row per weekend/holiday break: token moves at each checkpoint vs the actual open gap.

    token_close: token price (per raw token) indexed by bar END time (UTC), sorted.
    daily: underlying Open/Close indexed by session date (unadjusted).
    sessions: NYSE open/close (UTC) indexed by session date.
    split_days: dates on which the share split; a break that reopens on one is dropped,
        because the unadjusted opening gap would show the split, not the market.

    A break is also dropped when the token/share ratio at the close is more than `max_basis`
    away from its usual level (rolling median of neighbouring breaks). That ratio is the
    multiplier when the pool tracks the share (1.0 for most, 1.11 for STRCx, 8.0 for SNDKx
    after its split), so a large departure means nobody was arbitraging the pool.
    """
    split_days = set(split_days or ())
    rows = []
    dates = [d for d in sessions.index if d in daily.index]
    first_token = token_close.index[0] if len(token_close) else None
    for prev, cur in zip(dates, dates[1:]):
        last_close, next_open = sessions.loc[prev, "close"], sessions.loc[cur, "open"]
        hours = (next_open - last_close).total_seconds() / 3600
        if hours < min_hours or first_token is None or last_close < first_token:
            continue
        base = _asof(token_close, last_close)
        if base is None:
            continue
        close_px = float(daily.loc[prev, "Close"])
        row = {
            "last_session": str(prev),
            "next_session": str(cur),
            "hours_closed": round(hours, 1),
            "gap": daily.loc[cur, "Open"] / close_px - 1,
            "ratio_at_close": base / close_px,
            "split": any(prev < d <= cur for d in split_days),
        }
        ok = True
        for name in CHECKPOINTS:
            t = checkpoint_time(name, last_close, next_open)
            px = _asof(token_close, t, max_age=timedelta(hours=6))
            if px is None:
                ok = False
                break
            row[name] = px / base - 1
        if ok:
            # What a holder who waited could actually sell for: the pool price ~30 minutes after
            # the open (the hourly bar closing then), not the share's opening price.
            px_open = _asof(token_close, next_open + timedelta(minutes=30), max_age=timedelta(hours=1))
            row["token_open30"] = px_open / base - 1 if px_open is not None else np.nan
            rows.append(row)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    usual = df["ratio_at_close"].rolling(9, center=True, min_periods=3).median()
    df["basis_at_close"] = df["ratio_at_close"] / usual - 1
    df["excluded"] = (df["basis_at_close"].abs() > max_basis) | df["split"]
    return df


def _asof(series: pd.Series, t: pd.Timestamp, max_age: timedelta = timedelta(hours=3)) -> float | None:
    """Last value at or before t, if it is recent enough."""
    idx = series.index.searchsorted(t, side="right") - 1
    if idx < 0:
        return None
    if t - series.index[idx] > max_age:
        return None
    return float(series.iloc[idx])


@dataclass
class Calibration:
    checkpoint: str
    n: int
    corr: float | None
    beta: float | None  # Theil-Sen slope: median of pairwise slopes, robust to one wild weekend
    intercept: float | None
    hit_rate: float | None
    hit_n: int
    hit_ci: tuple[float, float] | None
    mae_zero: float | None  # error if you assume the stock opens flat
    mae_token: float | None  # error if you take the token move at face value
    mae_model_loo: float | None  # error of the fitted line, refitted without that weekend
    band_lo: float | None  # 16th percentile of out-of-sample errors
    band_hi: float | None  # 84th percentile of out-of-sample errors
    band_coverage: float | None  # share of weekends inside the band, each judged out-of-sample
    excluded: int = 0  # breaks dropped because the pool was not tracking the share at the close

    def to_dict(self) -> dict:
        return asdict(self)


def theil_sen(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """Median pairwise slope and median intercept. One outlier cannot drag the line."""
    i, j = np.triu_indices(len(x), k=1)
    dx = x[j] - x[i]
    keep = np.abs(dx) > 1e-12
    if not keep.any():
        return 0.0, float(np.median(y))
    slope = float(np.median((y[j] - y[i])[keep] / dx[keep]))
    return slope, float(np.median(y - slope * x))


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def calibrate(breaks: pd.DataFrame, checkpoint: str, min_move: float = 0.003) -> Calibration:
    """How well the token's move by `checkpoint` predicted the actual opening gap."""
    empty = Calibration(checkpoint, 0, None, None, None, None, 0, None, None, None, None, None, None, None)
    if breaks.empty or checkpoint not in breaks:
        return empty
    excluded = 0
    if "excluded" in breaks:
        excluded = int(breaks["excluded"].sum())
        breaks = breaks[~breaks["excluded"].astype(bool)]
    empty.excluded = excluded
    x = breaks[checkpoint].to_numpy(float)
    y = breaks["gap"].to_numpy(float)
    n = len(x)
    if n < 6:
        empty.n = n
        return empty
    beta, intercept = theil_sen(x, y)
    big = np.abs(x) >= min_move
    hits = int((np.sign(x[big]) == np.sign(y[big])).sum())
    # Leave-one-out: refit without each weekend, then predict it. These errors are honest.
    loo = np.empty(n)
    for i in range(n):
        mask = np.arange(n) != i
        b, a = theil_sen(x[mask], y[mask])
        loo[i] = y[i] - (b * x[i] + a)
    band_lo, band_hi = (float(q) for q in np.quantile(loo, [0.16, 0.84]))
    # Coverage of the band, also out-of-sample: band built without weekend i, then checked on it.
    inside = []
    for i in range(n):
        others = np.delete(loo, i)
        lo, hi = np.quantile(others, [0.16, 0.84])
        inside.append(lo <= loo[i] <= hi)
    return Calibration(
        checkpoint=checkpoint,
        n=n,
        corr=float(np.corrcoef(x, y)[0, 1]) if np.std(x) > 0 and np.std(y) > 0 else None,
        beta=beta,
        intercept=intercept,
        hit_rate=hits / int(big.sum()) if big.sum() else None,
        hit_n=int(big.sum()),
        hit_ci=wilson(hits, int(big.sum())),
        mae_zero=float(np.mean(np.abs(y))),
        mae_token=float(np.mean(np.abs(y - x))),
        mae_model_loo=float(np.mean(np.abs(loo))),
        band_lo=band_lo,
        band_hi=band_hi,
        band_coverage=float(np.mean(inside)),
        excluded=excluded,
    )


def wait_advantage(move: np.ndarray | float, gap: np.ndarray | float):
    """Extra proceeds from selling at the open instead of at the checkpoint, before trading costs.

    Both are measured from the last close: selling now gets (1 + move), waiting gets (1 + gap).
    """
    return (1 + np.asarray(gap)) / (1 + np.asarray(move)) - 1


def _cluster_boot(a: np.ndarray, clusters: np.ndarray, n_boot: int = 2000, seed: int = 7) -> dict:
    """95% intervals that respect clustering: resample whole weekends, not single rows.

    The same weekend moves many tokens together, so rows from one weekend are not independent.
    """
    ids, inv = np.unique(clusters, return_inverse=True)
    k = len(ids)
    if k < 5:
        return {}
    sums = np.bincount(inv, weights=a, minlength=k)
    wins = np.bincount(inv, weights=(a > 0).astype(float), minlength=k)
    counts = np.bincount(inv, minlength=k).astype(float)
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, k, size=(n_boot, k))
    tot = counts[pick].sum(axis=1)
    means = sums[pick].sum(axis=1) / tot
    rates = wins[pick].sum(axis=1) / tot
    return {
        "ci95": (float(np.quantile(means, 0.025)), float(np.quantile(means, 0.975))),
        "wait_better_ci95": (float(np.quantile(rates, 0.025)), float(np.quantile(rates, 0.975))),
    }


def _summary(a: np.ndarray, clusters: np.ndarray | None = None) -> dict:
    n = len(a)
    if n == 0:
        return {"n": 0}
    clusters = np.arange(n) if clusters is None else clusters
    out = {
        "n": n,
        "weekends": int(len(np.unique(clusters))),
        "mean": float(a.mean()),
        "median": float(np.median(a)),
        "wait_better": float((a > 0).mean()),
    }
    out.update(_cluster_boot(a, clusters))
    return out


def wait_stats(breaks: pd.DataFrame, checkpoint: str, threshold: float = 0.01, cluster_col: str = "next_session") -> dict:
    """Did selling at the checkpoint beat waiting for the open? All breaks, and after big moves.

    Both sides are pool prices of the token: at the checkpoint, and ~30 minutes after the open
    (`token_open30`), so waiting is not credited with selling at the share's fair value.
    Breaks without a post-open pool price are left out. Intervals resample whole weekends.
    Before trading costs; the live panel deducts price impact on both sides.
    """
    if breaks.empty or checkpoint not in breaks:
        return {"all": {"n": 0}, "after_drop": {"n": 0}, "after_rise": {"n": 0}}
    b = breaks[~breaks["excluded"].astype(bool)] if "excluded" in breaks else breaks
    later = "token_open30" if "token_open30" in b else "gap"
    b = b[b[later].notna()]
    x = b[checkpoint].to_numpy(float)
    a = wait_advantage(x, b[later].to_numpy(float))
    cl = b[cluster_col].astype(str).to_numpy() if cluster_col in b else None
    pick = lambda m: _summary(a[m], None if cl is None else cl[m])  # noqa: E731
    return {
        "threshold": threshold,
        "measured_at": "pool price 30 min after the open" if later == "token_open30" else "share opening price",
        "all": pick(np.ones(len(a), bool)),
        "after_drop": pick(x <= -threshold),
        "after_rise": pick(x >= threshold),
    }


def replay_last(breaks: pd.DataFrame, checkpoint: str) -> dict | None:
    """What the desk would have said at `checkpoint` in the most recent break, and what happened.

    The fit uses only earlier breaks, so this is a true out-of-sample check.
    """
    b = breaks[~breaks["excluded"].astype(bool)] if "excluded" in breaks else breaks
    if len(b) < 8:
        return None
    last, prior = b.iloc[-1], b.iloc[:-1]
    cal = calibrate(prior, checkpoint)
    proj = project_open(float(last[checkpoint]), cal, 1.0)
    if not proj:
        return None
    gap = float(last["gap"])
    return {
        "checkpoint": checkpoint,
        "last_session": last["last_session"],
        "next_session": last["next_session"],
        "move": float(last[checkpoint]),
        "expected_gap": proj["expected_gap"],
        "low_gap": proj["low_gap"],
        "high_gap": proj["high_gap"],
        "actual_gap": gap,
        "inside_band": bool(proj["low_gap"] <= gap <= proj["high_gap"]),
        "wait_expected": proj["wait_expected"],
        "wait_actual": float(wait_advantage(float(last[checkpoint]), float(last["token_open30"]) if pd.notna(last.get("token_open30", np.nan)) else gap)),
        "fit_n": cal.n,
    }


def project_open(move_now: float, cal: Calibration, ref_close: float) -> dict | None:
    """Expected opening price and a middle-68% band built from out-of-sample errors."""
    if cal.beta is None or cal.band_lo is None or not ref_close:
        return None
    mid = cal.beta * move_now + (cal.intercept or 0.0)
    lo, hi = mid + cal.band_lo, mid + cal.band_hi
    return {
        "expected_gap": mid,
        "low_gap": lo,
        "high_gap": hi,
        "expected_open": ref_close * (1 + mid),
        "low_open": ref_close * (1 + lo),
        "high_open": ref_close * (1 + hi),
        "band_coverage_in_history": cal.band_coverage,
        # Selling at the open instead of now, before trading costs (positive = waiting pays).
        "wait_expected": float(wait_advantage(move_now, mid)),
        "wait_low": float(wait_advantage(move_now, lo)),
        "wait_high": float(wait_advantage(move_now, hi)),
    }

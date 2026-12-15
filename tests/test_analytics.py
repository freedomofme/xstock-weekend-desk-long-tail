import math

import numpy as np
import pandas as pd
import pytest

from xdesk import analytics


def test_premium_removes_multiplier():
    # SPYx on 2 Dec 2026: pools at 745.19 per raw token, SPY at 739.59, multiplier 1.00573.
    p = analytics.premium(745.19, 739.59, 1.00573)
    assert p["naive"] == pytest.approx(0.00757, abs=1e-5)
    assert p["adjusted"] == pytest.approx(0.00183, abs=1e-4)
    assert p["fair_per_token"] == pytest.approx(739.59 * 1.00573)


def test_premium_rejects_bad_inputs():
    assert analytics.premium(0, 100, 1)["adjusted"] is None
    assert analytics.premium(100, 100, 0)["naive"] is None


def test_execution_cost_sign():
    assert analytics.execution_cost("sell", 99, 100) == pytest.approx(0.01)
    assert analytics.execution_cost("buy", 101, 100) == pytest.approx(0.01)
    assert analytics.execution_cost("sell", 101, 100) == pytest.approx(-0.01)  # better than fair
    assert analytics.execution_cost("buy", 0, 100) is None


def test_pool_dispersion_ignores_thin_and_stale_pools():
    # Real case: an NVDAx/SPYx pool with $53k liquidity but $6k volume sat 4% off.
    d = analytics.pool_dispersion([(100, 1e6, 1e6), (101, 2e5, 5e4), (150, 1_000, 1e5), (104.2, 53_000, 6_000)])
    assert d["pools"] == 2
    assert d["spread"] == pytest.approx(1 / 100.5)
    assert d["stale_pools"] == 1 and d["stale_far"] == 1


def test_wilson_bounds():
    lo, hi = analytics.wilson(10, 13)
    assert 0.46 < lo < 0.5 and 0.9 < hi < 0.95
    assert analytics.wilson(0, 0) is None


def _week_fixture(gaps, moves):
    """Build Fri/Mon sessions where the token moves `moves` over each weekend."""
    fridays = pd.date_range("2026-01-02", periods=len(gaps), freq="7D")
    sessions, daily, ticks = {}, {}, []
    price = 100.0
    for fri, gap, mv in zip(fridays, gaps, moves):
        mon = fri + pd.Timedelta(days=3)
        f_close = pd.Timestamp(fri.date(), tz="UTC") + pd.Timedelta(hours=21)
        m_open = pd.Timestamp(mon.date(), tz="UTC") + pd.Timedelta(hours=14, minutes=30)
        sessions[fri.date()] = {"open": f_close - pd.Timedelta(hours=6.5), "close": f_close}
        sessions[mon.date()] = {"open": m_open, "close": m_open + pd.Timedelta(hours=6.5)}
        daily[fri.date()] = {"Open": price, "Close": price}
        daily[mon.date()] = {"Open": price * (1 + gap), "Close": price * (1 + gap)}
        # Hourly token bars across the weekend: flat until Saturday, then the full move.
        t = f_close - pd.Timedelta(hours=2)
        while t <= m_open + pd.Timedelta(hours=1):
            moved = t >= f_close + pd.Timedelta(hours=30)
            ticks.append((t, price * (1 + mv) if moved else price))
            t += pd.Timedelta(hours=1)
        price *= 1 + gap
    s = pd.Series([p for _, p in ticks], index=pd.DatetimeIndex([t for t, _ in ticks]))
    return s, pd.DataFrame.from_dict(daily, orient="index"), pd.DataFrame.from_dict(sessions, orient="index")


def test_build_breaks_and_calibrate_recovers_beta():
    rng = np.random.default_rng(0)
    moves = rng.normal(0, 0.01, 20)
    gaps = 1.5 * moves + rng.normal(0, 0.001, 20)
    token, daily, sessions = _week_fixture(gaps, moves)
    breaks = analytics.build_breaks(token, daily, sessions)
    assert len(breaks) == 20
    assert np.allclose(breaks["eve"].to_numpy(), moves, atol=1e-9)
    # close+24h is before the move arrives in this fixture.
    assert np.allclose(breaks["close+24h"].to_numpy(), 0, atol=1e-12)
    cal = analytics.calibrate(breaks, "eve")
    assert cal.n == 20
    assert cal.beta == pytest.approx(1.5, abs=0.05)
    assert cal.mae_model_loo < cal.mae_zero
    assert 0 <= cal.band_coverage <= 1
    assert cal.band_lo < 0 < cal.band_hi


def test_theil_sen_ignores_one_wild_weekend():
    x = np.array([-0.02, -0.01, 0.0, 0.01, 0.02, 0.03, 0.05])
    y = 2 * x
    y[-1] = 0.33  # one extreme gap, like NVDA on 23 Nov 2026
    slope, intercept = analytics.theil_sen(x, y)
    assert slope == pytest.approx(2.0)
    assert intercept == pytest.approx(0.0, abs=1e-12)
    ols_slope = np.polyfit(x, y, 1)[0]
    assert ols_slope > 3  # least squares gets dragged


def test_build_breaks_skips_normal_overnights():
    token, daily, sessions = _week_fixture([0.01, -0.01], [0.01, -0.01])
    # Add a Tuesday right after Monday: Mon close -> Tue open is ~17.5h, not a break.
    mon = sorted(sessions.index)[1]
    tue = mon + pd.Timedelta(days=1)
    sessions.loc[tue] = {"open": sessions.loc[mon, "open"] + pd.Timedelta(days=1), "close": sessions.loc[mon, "close"] + pd.Timedelta(days=1)}
    daily.loc[tue] = {"Open": 1.0, "Close": 1.0}
    sessions = sessions.sort_index()
    daily = daily.sort_index()
    breaks = analytics.build_breaks(token, daily, sessions)
    assert all(b["hours_closed"] >= 30 for _, b in breaks.iterrows())


def test_breaks_with_untracked_pool_are_excluded():
    rng = np.random.default_rng(1)
    moves = rng.normal(0, 0.01, 12)
    gaps = moves.copy()
    token, daily, sessions = _week_fixture(gaps, moves)
    # Launch-week style mispricing: the first weekend's pool sits 10x away from the share.
    first_close = sessions.iloc[0]["close"]
    token[token.index <= first_close + pd.Timedelta(days=4)] *= 10
    breaks = analytics.build_breaks(token, daily, sessions)
    assert bool(breaks.iloc[0]["excluded"]) and not breaks.iloc[1:]["excluded"].any()
    cal = analytics.calibrate(breaks, "eve")
    assert cal.excluded == 1 and cal.n == 11


def test_wait_advantage_and_stats():
    # Token fell 2% by Sunday, stock opened only 1% down: waiting got ~1.02% more.
    assert analytics.wait_advantage(-0.02, -0.01) == pytest.approx(0.99 / 0.98 - 1)
    b = pd.DataFrame({"eve": [-0.02, -0.015, 0.0, 0.012, 0.001], "gap": [-0.01, -0.012, 0.002, 0.02, 0.0], "excluded": [False, False, False, False, True]})
    s = analytics.wait_stats(b, "eve")
    assert s["all"]["n"] == 4  # excluded break dropped
    assert s["after_drop"]["n"] == 2 and s["after_drop"]["wait_better"] == 1.0
    assert s["after_rise"]["n"] == 1 and s["after_rise"]["mean"] > 0


def test_calibrate_small_sample_is_empty():
    df = pd.DataFrame({"eve": [0.01, 0.02], "gap": [0.01, 0.02]})
    cal = analytics.calibrate(df, "eve")
    assert cal.beta is None and cal.n == 2


def test_project_open_band():
    cal = analytics.Calibration("eve", 30, 0.8, 2.0, 0.0, 0.7, 20, (0.5, 0.85), 0.01, 0.008, 0.006, -0.01, 0.015, 0.7)
    p = analytics.project_open(0.01, cal, 100.0)
    assert p["expected_open"] == pytest.approx(102.0)
    assert p["low_open"] == pytest.approx(101.0)
    assert p["high_open"] == pytest.approx(103.5)
    assert not math.isnan(p["band_coverage_in_history"])


def test_replay_last_is_out_of_sample():
    rng = np.random.default_rng(3)
    moves = rng.normal(0, 0.01, 15)
    gaps = 0.8 * moves + rng.normal(0, 0.002, 15)
    token, daily, sessions = _week_fixture(gaps, moves)
    breaks = analytics.build_breaks(token, daily, sessions)
    r = analytics.replay_last(breaks, "eve")
    assert r["fit_n"] == 14  # the replayed break is not in the fit
    assert r["actual_gap"] == pytest.approx(gaps[-1])
    assert r["move"] == pytest.approx(moves[-1])
    assert r["low_gap"] <= r["expected_gap"] <= r["high_gap"]


def test_exclusion_uses_usual_ratio_not_one():
    # A token at a steady 1.11 multiplier (STRCx-like) must not be dropped; a split day must be.
    rng = np.random.default_rng(5)
    moves = rng.normal(0, 0.01, 12)
    token, daily, sessions = _week_fixture(moves, moves)
    token = token * 1.11
    split_day = sorted(sessions.index)[5]  # a Monday in the fixture
    breaks = analytics.build_breaks(token, daily, sessions, split_days={split_day})
    assert breaks["excluded"].sum() == 1
    assert bool(breaks.loc[breaks["next_session"] == str(split_day), "excluded"].iloc[0])


def test_wait_stats_uses_pool_price_after_open_and_clusters_weekends():
    # Ten tokens, each with the same five weekends: 50 rows but only 5 independent weekends.
    rows = []
    for tok in range(10):
        for w, (x, open30, gap) in enumerate([(-0.02, -0.01, 0.0), (-0.015, -0.012, 0.01), (-0.03, -0.01, 0.02), (-0.012, -0.02, -0.03), (-0.02, -0.018, 0.0)]):
            rows.append({"eve": x, "token_open30": open30, "gap": gap, "excluded": False, "next_session": f"2026-0{w + 1}-05"})
    df = pd.DataFrame(rows)
    s = analytics.wait_stats(df, "eve")
    d = s["after_drop"]
    assert d["n"] == 50 and d["weekends"] == 5
    assert s["measured_at"].startswith("pool price")
    # Advantage uses the pool price after the open, not the share's opening gap.
    assert d["median"] == pytest.approx(analytics.wait_advantage(-0.015, -0.012))
    # Clustered interval is honest about having 5 weekends, not 50 rows: it is wide.
    lo, hi = d["ci95"]
    naive_half = 1.96 * np.std(analytics.wait_advantage(df["eve"], df["token_open30"]), ddof=1) / np.sqrt(50)
    assert (hi - lo) / 2 > naive_half

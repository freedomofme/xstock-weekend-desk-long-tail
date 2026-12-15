"""Recompute every number quoted in the README from live data, and write docs/findings.md.

Run:  .venv/bin/python scripts/reproduce_findings.py
Needs a Coingecko key in .env for full history (public API: 180 days only).
"""
from __future__ import annotations

import statistics as st
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xdesk import analytics, reference, service, solana_rpc  # noqa: E402

OUT = ROOT / "docs" / "findings.md"


# The 20 most-traded xStocks on 4 Dec 2026, when the README numbers were computed. Fixed, so the
# numbers can be reproduced on any later day (the live page follows volume instead).
FINDINGS_SET = [
    "nvidia-xstock", "coinbase-xstock", "tesla-xstock", "circle-xstock", "robinhood-xstock", "apple-xstock",
    "sp500-xstock", "amazon-xstock", "microstrategy-xstock", "meta-xstock", "alphabet-xstock", "gold-xstock",
    "mcdonald-s-xstock", "berkshire-hathaway-xstock", "nasdaq-xstock", "sandisk-corporation-xstock",
    "amd-xstock", "gamestop-xstock", "microsoft-xstock", "strategy-pp-variable-xstock",
]


def pct(x, d=2, sign=True):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def main() -> None:
    now = datetime.now(timezone.utc)
    clock = reference.session_clock()
    assets = service.universe(ids=FINDINGS_SET)
    mints = solana_rpc.get_mints([a["mint"] for a in assets])
    lines = [f"# Findings, recomputed {now:%Y-%m-%d %H:%M} UTC", "", f"Tracked: {len(assets)} xStocks (the 20 most traded on 4 Dec 2026, fixed). NYSE {'open' if clock['is_open'] else 'closed'} at run time.", ""]

    # 1. Multipliers: stored field vs the one in force, and what each does to the premium.
    lines += ["## 1. Shares per token: stored field vs in force", "",
              "| Token | Stored `multiplier` | `newMultiplier` | Effective since | In force now | Share price used | Premium, naive | Premium, stored field | Premium, in force |",
              "|---|---|---|---|---|---|---|---|---|"]
    stale = []
    for a in assets:
        mi = mints.get(a["mint"])
        if not mi or not a["underlying"] or not a["price"]:
            continue
        ref = service._reference_snapshot(a["underlying"], clock)
        if not ref.get("available"):
            continue
        # Compare like with like: the latest share trade (pre/post-market included) if it is fresh.
        fresh = ref.get("last_trade_at") and (now - pd.Timestamp(ref["last_trade_at"]).to_pydatetime()).total_seconds() < 1800
        basis = ref["last_trade"] if fresh else ref["last_close"]
        basis_label = f"{basis:.2f} ({'last trade' if fresh else 'close'})"
        naive = analytics.premium(a["price"], basis, 1.0)["adjusted"]
        stored = analytics.premium(a["price"], basis, mi.multiplier)["adjusted"]
        eff = analytics.premium(a["price"], basis, mi.current_multiplier)["adjusted"]
        since = mi.new_multiplier_at.strftime("%Y-%m-%d %H:%M") if mi.new_multiplier_at else "—"
        if abs(mi.current_multiplier - mi.multiplier) > 1e-12:
            stale.append(a["symbol"])
        lines.append(f"| {a['symbol']} | {mi.multiplier:.6f} | {mi.new_multiplier if mi.new_multiplier is not None else '—'} | {since} | {mi.current_multiplier:.6f} | {basis_label} | {pct(naive)} | {pct(stored)} | {pct(eff)} |")
    lines += ["", f"Stored field already superseded for {len(stale)} of {len(assets)}: {', '.join(stale)}.",
              "Share price: latest trade within 30 minutes, pre/post-market included, else the last close (Yahoo Finance). Token price: Coingecko onchain price per raw token.", ""]

    # 2. Weekend track record per token and checkpoint.
    lines += ["## 2. Weekend and holiday track record", "",
              "| Token | Breaks | Dropped | Checkpoint | Direction right | Miss: flat open | Miss: token | Miss: fit (LOO) | Cut vs flat | 68% band held |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    gains = {cp: [] for cp in analytics.CHECKPOINTS}
    hits = {cp: [0, 0] for cp in analytics.CHECKPOINTS}
    pooled = {cp: [] for cp in analytics.CHECKPOINTS}
    total_breaks = total_dropped = 0
    replays = []
    for a in assets:
        if not a["underlying"]:
            continue
        pv = service.pools_view(a["mint"])
        cal = service.calibration_view(a["id"], a["mint"], a["underlying"], pv["pools"])
        if not cal.get("available"):
            continue
        b = pd.DataFrame(cal["breaks"])
        first = True
        for cp in analytics.CHECKPOINTS:
            c = cal["calibration"][cp]
            if not c["n"] or c["mae_zero"] is None:
                continue
            gain = 1 - min(c["mae_model_loo"], c["mae_token"]) / c["mae_zero"]
            gains[cp].append(gain)
            hits[cp][0] += round(c["hit_rate"] * c["hit_n"]) if c["hit_rate"] is not None else 0
            hits[cp][1] += c["hit_n"]
            if first:
                total_breaks += c["n"]
                total_dropped += c.get("excluded", 0)
            lines.append(f"| {a['symbol'] if first else ''} | {c['n'] if first else ''} | {c.get('excluded', 0) if first else ''} | {cp} | {pct(c['hit_rate'], 0, False)} of {c['hit_n']} | {pct(c['mae_zero'], 2, False)} | {pct(c['mae_token'], 2, False)} | {pct(c['mae_model_loo'], 2, False)} | {pct(gain, 0)} | {pct(c['band_coverage'], 0, False)} |")
            first = False
            keep = b[~b["excluded"].astype(bool)]
            pooled[cp].append(pd.DataFrame({cp: keep[cp], "gap": keep["gap"], "token_open30": keep.get("token_open30"), "next_session": keep["next_session"]}))
        r = (cal.get("replay") or {}).get("eve")
        if r:
            replays.append((a["symbol"], r))
    lines += ["", f"Total: {total_breaks} breaks across tokens with a listed share; {total_dropped} dropped (token/share ratio at the close more than 5% off its usual level, or a split on the reopening day).", "",
              "| Checkpoint | Median cut in miss vs flat open | Range | Direction right (pooled) |", "|---|---|---|---|"]
    for cp, desc in analytics.CHECKPOINTS.items():
        g = gains[cp]
        if g:
            lines.append(f"| {desc} | {pct(st.median(g), 0)} | {pct(min(g), 0)} to {pct(max(g), 0)} | {pct(hits[cp][0] / hits[cp][1], 0, False)} of {hits[cp][1]} |")

    # 3. Sell now vs wait, pooled across tokens.
    lines += ["", "## 3. Sell at the checkpoint, or wait for the open? (pooled, before trading costs)", "",
              "Both sides are the token's pool price: at the checkpoint, and about 30 minutes after the open. "
              "Rows are token-weekends; one weekend moves many tokens together, so the 95% intervals resample whole weekends (cluster bootstrap, 2,000 draws).", "",
              "| Checkpoint | Situation | Token-weekends | Distinct weekends | Waiting did better (95% CI) | Median extra from waiting | Mean (95% CI) |", "|---|---|---|---|---|---|---|"]
    for cp in ("eve", "open-1h"):
        df = pd.concat(pooled[cp]) if pooled[cp] else pd.DataFrame(columns=[cp, "gap"])
        s = analytics.wait_stats(df, cp)
        for key, label in (("all", "all"), ("after_drop", "token down 1%+"), ("after_rise", "token up 1%+")):
            v = s[key]
            if v.get("n"):
                ci = f" ({pct(v['ci95'][0])} to {pct(v['ci95'][1])})" if "ci95" in v else ""
                wci = f" ({pct(v['wait_better_ci95'][0], 0, False)}–{pct(v['wait_better_ci95'][1], 0, False)})" if "wait_better_ci95" in v else ""
                lines.append(f"| {cp} | {label} | {v['n']} | {v['weekends']} | {pct(v['wait_better'], 0, False)}{wci} | {pct(v['median'])} | {pct(v['mean'])}{ci} |")

    # 4. Last weekend, replayed out-of-sample.
    lines += ["", "## 4. Last weekend, replayed (fit excludes it)", "", "| Token | Break | Token move by Sunday 22:00 UTC | Desk said (68% range) | Opened | Inside |", "|---|---|---|---|---|---|"]
    inside = 0
    for sym, r in replays:
        inside += r["inside_band"]
        lines.append(f"| {sym} | {r['last_session']} → {r['next_session']} | {pct(r['move'])} | {pct(r['expected_gap'])} ({pct(r['low_gap'])} to {pct(r['high_gap'])}) | {pct(r['actual_gap'])} | {'yes' if r['inside_band'] else 'no'} |")
    if replays:
        lines += ["", f"{inside} of {len(replays)} landed inside the 68% range."]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

"""A live, pre-registered test of the weekend panel.

    python scripts/weekend_log.py record   # during a weekend: save what the panel says for every token, timestamped
    python scripts/weekend_log.py score    # after Monday's open (+1h): compare each record with what happened

`record` writes docs/live_test/<open-session>.json (append-only: one entry per run). Commit and push it right
away, so the git history proves it was written before the open. `score` rebuilds the weekend history with the
same pipeline as the page, reads the real opening gap and the token's pool price ~30 minutes after the open,
and writes docs/live_test/<open-session>.md. Right or wrong, every record is scored.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from xdesk import analytics, reference, service  # noqa: E402
from xdesk.config import SETTINGS  # noqa: E402

OUT = ROOT / "docs" / "live_test"
SIZE = 10_000
THIN_IMPACT = 0.02  # same as web/app.js


def panel_numbers(v: dict) -> dict | None:
    """The decision panel's $10k row and verdict, computed exactly as web/app.js decisionPanel() does."""
    pr = v.get("projection")
    if not pr or pr.get("expected_open") is None:
        return None
    q = next((q for q in v["quotes"] if q["side"] == "sell" and q["available"] and q["usd_size"] == SIZE
              and q.get("cost_vs_fair") is not None), None)
    if not q:
        return None
    now = -q["cost_vs_fair"]
    impact = max(0.0, q.get("cost_vs_onchain_mid") or 0.0)
    at_open = lambda g: (1 + g) * (1 - impact) - 1  # noqa: E731
    w_exp, w_lo, w_hi = at_open(pr["expected_gap"]), at_open(pr["low_gap"]), at_open(pr["high_gap"])
    adv = (1 + w_exp) / (1 + now) - 1
    lo, hi = (1 + w_lo) / (1 + now) - 1, (1 + w_hi) / (1 + now) - 1
    seen = pr.get("max_abs_move_seen")
    if impact > THIN_IMPACT:
        verdict = "no reading: thin"
    elif seen is not None and abs(pr["move_since_close"]) > seen:
        verdict = "no reading: outside history"
    else:
        verdict = "wait" if lo > 0 else "sell" if hi < 0 else "too close"
    return {
        "checkpoint": pr["checkpoint"],
        "token_move_since_close": pr["move_since_close"],
        "token_at_close": pr["token_at_close"],
        "expected_gap": pr["expected_gap"], "low_gap": pr["low_gap"], "high_gap": pr["high_gap"],
        "sell_now_10k_vs_fair": now, "sell_price_per_token_10k": q["price_per_token"], "impact_10k": impact,
        "wait_expected_10k": adv, "wait_low_10k": lo, "wait_high_10k": hi,
        "verdict": verdict, "history": pr.get("history"),
    }


def record() -> Path:
    clock = reference.session_clock()
    if not clock["long_break"] or clock["is_open"] or clock.get("pinned"):
        sys.exit("Not in a real weekend or holiday break: nothing to record.")
    rows = []
    for a in service.universe():
        if not a.get("underlying"):
            continue
        try:
            v = service.asset_view(a["id"])
        except Exception as exc:  # noqa: BLE001
            rows.append({"symbol": a["symbol"], "error": str(exc)[:200]})
            continue
        p = panel_numbers(v)
        if p:
            rows.append({"symbol": a["symbol"], "id": a["id"], "ticker": v["reference"]["ticker"],
                         "share_close": v["reference"]["last_close"], "multiplier": v["mint"]["multiplier"], **p})
    path = OUT / f"{clock['next_open_session']}.json"
    OUT.mkdir(parents=True, exist_ok=True)
    log = json.loads(path.read_text()) if path.exists() else {
        "last_close": clock["last_close"], "next_open": clock["next_open"], "records": []}
    log["records"].append({"recorded_at": datetime.now(timezone.utc).isoformat(), "rows": rows})
    path.write_text(json.dumps(log, indent=1, default=float))
    ok = [r for r in rows if "verdict" in r]
    print(f"{path.relative_to(ROOT)}: {len(ok)} tokens at {ok[0]['checkpoint'] if ok else '?'};",
          {k: sum(r['verdict'] == k for r in ok) for k in ("wait", "sell", "too close", "no reading: thin", "no reading: outside history")})
    return path


def _pct(x, d=2):
    return "—" if x is None else f"{x * 100:+.{d}f}%"


def score(session: str | None = None) -> Path:
    files = sorted(OUT.glob("*.json"))
    path = OUT / f"{session}.json" if session else files[-1]
    log = json.loads(path.read_text())
    target = path.stem
    # Rebuild each token's history (fresh) and take the break that ends on the target session.
    actual = {}
    ids = sorted({r["id"] for rec in log["records"] for r in rec["rows"] if "id" in r})
    # Look the recorded tokens up by id: one may have dropped out of today's top 20 since the record.
    assets = {a["id"]: a for a in service.universe(ids=ids)}
    for sym_id in ids:
        (SETTINGS.cache_dir / f"calib_{sym_id}.json").unlink(missing_ok=True)
        a = assets.get(sym_id)
        if not a:
            continue
        cal = service.calibration_view(sym_id, a["mint"], a["underlying"], service.pools_view(a["mint"])["pools"])
        row = next((b for b in cal.get("breaks", []) if str(b["next_session"])[:10] == target), None)
        if row:
            actual[sym_id] = row
    lines = [f"# Live test: the weekend before {target}", "",
             f"Recorded before the open (see git history of `{path.name}`), scored after it by `scripts/weekend_log.py score`.",
             "Verdict rule as on the page: waiting favoured if the whole 68% range of 'waiting gets' ($10k) is above zero, "
             "selling favoured if it is all below zero, otherwise too close to call; no reading if $10k moves the pool more than 2% or the token's move is larger than any in its history at that point. 'Waiting got' uses the token's pool price "
             "~30 minutes after the open, after the same price impact, against the Jupiter quote at the time of the record.", ""]
    for rec in log["records"]:
        rows = [r for r in rec["rows"] if "verdict" in r]
        if not rows:
            continue
        lines += [f"## Recorded {rec['recorded_at'][:16].replace('T', ' ')} UTC (checkpoint {rows[0]['checkpoint']})", "",
                  "| Token | Token move | Desk: open gap (68% range) | Real gap | In range | Verdict | Desk: waiting gets | Waiting got |",
                  "|---|---|---|---|---|---|---|---|"]
        inside = n = right = called = 0
        for r in sorted(rows, key=lambda r: r["symbol"]):
            b = actual.get(r["id"])
            if not b or b.get("gap") is None:
                lines.append(f"| {r['symbol']} | {_pct(r['token_move_since_close'])} | {_pct(r['expected_gap'])} "
                             f"({_pct(r['low_gap'], 1)} to {_pct(r['high_gap'], 1)}) | not yet | | {r['verdict']} | {_pct(r['wait_expected_10k'])} | |")
                continue
            gap = b["gap"]
            ins = r["low_gap"] <= gap <= r["high_gap"]
            got = None
            if b.get("token_open30") is not None and r.get("token_at_close"):
                p30 = r["token_at_close"] * (1 + b["token_open30"])
                got = p30 * (1 - r["impact_10k"]) / r["sell_price_per_token_10k"] - 1
            n += 1
            inside += ins
            mark = ""
            if r["verdict"] in ("wait", "sell") and got is not None:
                called += 1
                ok = (got > 0) == (r["verdict"] == "wait")
                right += ok
                mark = " ✓" if ok else " ✗"
            lines.append(f"| {r['symbol']} | {_pct(r['token_move_since_close'])} | {_pct(r['expected_gap'])} "
                         f"({_pct(r['low_gap'], 1)} to {_pct(r['high_gap'], 1)}) | {_pct(gap)} | {'✓' if ins else '✗'} | "
                         f"{r['verdict']}{mark} | {_pct(r['wait_expected_10k'])} | {_pct(got)} |")
        lines += ["", f"Real open inside the 68% range: **{inside} of {n}** (the range is built to hold about two times in three). "
                  f"Clear calls (wait or sell): {called}, right {right}.", ""]
    md = path.with_suffix(".md")
    md.write_text("\n".join(lines))
    print(md.relative_to(ROOT))
    return md


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "record"
    record() if cmd == "record" else score(sys.argv[2] if len(sys.argv) > 2 else None)

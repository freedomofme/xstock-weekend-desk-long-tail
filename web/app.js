"use strict";
const $ = (s) => document.querySelector(s);

// Coingecko attribution, per brand.coingecko.com/resources/attribution-guide:
// official logo from the Brand Kit, linked, placed right below the data it credits.
const CG_URL = "https://www.coingecko.com/en/api?utm_source=xstock-weekend-desk&utm_medium=referral";
function attribution(label) {
  return `<div class="attrib">${label}
    <a href="${CG_URL}" target="_blank" rel="noopener" aria-label="Coingecko API">
      <picture>
        <source srcset="/static/brand/coingecko-api-on-dark.svg" media="(prefers-color-scheme: dark)">
        <img src="/static/brand/coingecko-api-on-light.svg" alt="Coingecko API">
      </picture>
    </a></div>`;
}
document.querySelectorAll("[data-attrib]").forEach((el) => (el.outerHTML = attribution(el.dataset.attrib)));
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const usd = (v, d = 2) => (v == null ? "—" : "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));
const pct = (v, d = 2, sign = true) => (v == null ? "—" : (sign && v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%");
const bps = (v) => (v == null ? "—" : (v * 1e4).toFixed(1) + " bp");
const cls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

let OVERVIEW = null;

function renderClock(c) {
  if (c.pinned) { $("#clock").innerHTML = `<b class="closed">Demo clock pinned to ${fmtTime(c.now)}</b> · prices are live`; return; }
  const hrs = c.next_open ? Math.max(0, (new Date(c.next_open) - Date.now()) / 36e5) : null;
  $("#clock").innerHTML = c.is_open
    ? `NYSE <b class="open">open</b> · premiums are live against the share price`
    : `NYSE <b class="closed">${c.long_break ? "closed for the weekend/holiday" : "closed overnight"}</b> · opens ${fmtTime(c.next_open)}${hrs != null ? ` (in ${hrs.toFixed(1)} h)` : ""}`;
}

function controlChips(list) {
  if (!list || !list.length) return '<span class="muted">none found</span>';
  const short = { freeze: "freeze", pause: "pause", "move or burn": "claw back", "run custom": "hook" };
  return list.map((c) => {
    const k = Object.keys(short).find((s) => c.startsWith(s));
    return `<span class="chip warn" title="${esc(c)}">${esc(k ? short[k] : c)}</span>`;
  }).join("");
}

function showSnapshotBanner(data) {
  if (!data || !data.snapshot_at) return;
  const b = $("#banner");
  b.textContent = `Live data is temporarily unavailable, so this shows the last saved snapshot (${fmtTime(data.snapshot_at)}). Prices and quotes are not current.`;
  b.classList.remove("hidden");
}

function renderOverview(data) {
  OVERVIEW = data;
  showSnapshotBanner(data);
  renderClock(data.clock);
  const closed = !data.clock.is_open;
  const anyFresh = data.assets.some((a) => a.reference && a.reference.basis_kind && a.reference.basis_kind !== "close");
  const weekendMode = closed && !anyFresh;
  $("#col-main").textContent = weekendMode ? "Token move since close" : "Premium";
  $("#col-main").title = weekendMode
    ? "Token price now vs last close × multiplier: what the token implies for the next open"
    : "Token price vs the latest share price × multiplier (regular or pre/after-market trade from the last 30 minutes)";
  const rows = data.assets.map((a) => {
    const p = a.premium || {};
    const kind = a.reference && a.reference.basis_kind;
    const main = weekendMode ? a.move_since_close : p.adjusted;
    const tag = !weekendMode && kind === "extended" ? ' <span class="chip" title="vs the pre/after-market trade">ext</span>' : !weekendMode && kind === "close" ? ' <span class="chip" title="no recent trade: vs the last close">close</span>' : "";
    const pending = a.multiplier_change && a.multiplier_change.pending
      ? ` <span class="chip warn" title="Scheduled ${esc(fmtTime(a.multiplier_change.at))}">→ ${a.multiplier_change.to.toFixed(5)}</span>` : "";
    const ref = a.reference && a.reference.available
      ? `${esc(a.underlying)} ${usd(weekendMode ? a.reference.last_close : a.reference.basis_price)}`
      : `<span class="muted">${a.underlying ? "unavailable" : "no listed share"}</span>`;
    return `<tr data-id="${esc(a.id)}">
      <td><span class="sym">${a.image ? `<img src="${esc(a.image)}" alt="">` : ""}${esc(a.symbol)}${a.included_for === "split" || a.split_lag
        ? `<span class="chip warn" title="${a.included_for === "split" ? "Outside the top 20 by volume; listed because its" : "Its"} stored multiplier field still shows the pre-split value">split</span>` : ""}</span></td>
      <td>${usd(a.price)}</td>
      <td>${ref}</td>
      <td class="${cls(main)}"><b>${pct(main)}</b>${tag}</td>
      <td class="strike">${pct(p.naive)}</td>
      <td>${a.multiplier ? a.multiplier.toFixed(5) : "—"}${pending}</td>
      <td>${controlChips(a.issuer_controls)}</td>
    </tr>`;
  });
  $("#overview tbody").innerHTML = rows.join("") || '<tr><td colspan="7" class="muted">No assets.</td></tr>';
  document.querySelectorAll("#overview tbody tr[data-id]").forEach((tr) => tr.addEventListener("click", () => openAsset(tr.dataset.id)));
}

// ------------------------------------------------------------ detail

let DETAIL = null;

async function openAsset(id) {
  $("#detail").classList.remove("hidden");
  $("#d-title").textContent = "Loading…";
  $("#d-headline").innerHTML = '<span class="muted">Fetching pools, quotes and weekend history (first load of an asset can take a minute)…</span>';
  ["#d-quotes", "#d-pools", "#d-stats", "#d-scatter", "#d-risk", "#d-cp-tabs"].forEach((s) => ($(s).innerHTML = ""));
  $("#detail").scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    DETAIL = await api(`/api/asset/${encodeURIComponent(id)}`);
    renderDetail(DETAIL);
  } catch (e) {
    $("#d-headline").innerHTML = `<span class="err">Could not load: ${esc(e.message)}</span>`;
  }
}

function renderDetail(v) {
  showSnapshotBanner(v);
  const a = v.asset, m = v.mint, ref = v.reference, closed = !v.clock.is_open;
  $("#d-title").textContent = `${a.symbol} · ${a.name}`;
  // Headline: the one thing a holder wants to know.
  let head = "";
  if (!ref.available) {
    head = `<div class="big">No listed share to compare with</div><div class="why">${esc(a.name)} is not publicly traded, so there is no fair value. Treat its price as sentiment only.</div>`;
  } else if (closed && v.projection && v.projection.expected_open != null) {
    head = decisionPanel(v);
  } else if (v.premium && closed && ref.basis_kind === "close") {
    const p = v.premium;
    head = `<div class="big ${cls(p.adjusted)}">Token ${pct(p.adjusted, 2)} vs the last close</div>
      <div class="why">Pools at ${usd(v.onchain_mid)} per token against ${esc(ref.ticker)}'s ${usd(ref.last_close)} close × ${m.multiplier.toFixed(5)} shares per token.
      ${v.clock.long_break
        ? `No weekend reading for this token: ${esc((v.calibration && v.calibration.reason) || "its history is not available")}.`
        : "This is an ordinary overnight, so no opening forecast: the track record below is built from weekends and holidays only."}</div>`;
  } else if (v.premium) {
    const p = v.premium;
    head = `<div class="big ${cls(p.adjusted)}">${pct(p.adjusted, 3)} ${p.adjusted >= 0 ? "premium" : "discount"} to fair value</div>
      <div class="why">Pools at ${usd(v.onchain_mid)} per token; fair value ${usd(p.fair_per_token)} = ${esc(ref.ticker)} ${usd(ref.basis_price)}${ref.basis_kind === "extended" ? " (pre/after-market trade)" : ""} × ${m.multiplier.toFixed(5)} shares per token.
      A naive comparison would say ${pct(p.naive, 3)}${p.stored_field != null
        ? `; reading the mint's stored multiplier field (${p.stored_multiplier.toFixed(6)}, already superseded) would say ${pct(p.stored_field, 3)}` : ""}.</div>`;
  }
  if (!(closed && v.projection) && v.calibration && v.calibration.replay) head += replayCard(v);
  $("#d-headline").innerHTML = head;

  // Quotes. Fair value is only a fair benchmark while the share price is fresh; against a stale
  // close (weekend, overnight) the "cost" would be mostly the token's move, so use the pool mid.
  const freshFair = ref.available && ref.basis_kind && ref.basis_kind !== "close";
  $("#d-quotes-note").textContent = freshFair
    ? "Live Jupiter quotes (nothing is signed or sent). Cost is measured against fair value: the listed share price × multiplier."
    : `Live Jupiter quotes (nothing is signed or sent). ${ref.available ? `${ref.ticker} is not trading, so` : "With no listed share,"} cost is the price impact against the current pool price (${usd(v.onchain_mid)}); the move since the close is in the panel above.`;
  const qrows = ["sell", "buy"].map((side) => {
    const cells = v.quotes.filter((q) => q.side === side).map((q) => {
      const c = freshFair ? (q.cost_vs_fair ?? q.cost_vs_onchain_mid) : (q.cost_vs_onchain_mid ?? q.cost_vs_fair);
      return `<td class="${c > 0.003 ? "neg" : ""}" title="${esc((q.route || []).join(" + "))}">${q.available ? bps(c) : "no route"}</td>`;
    });
    return `<tr><td>${side === "sell" ? "Sell" : "Buy"}</td>${cells.join("")}</tr>`;
  });
  const sizes = [...new Set(v.quotes.map((q) => q.usd_size))];
  $("#d-quotes").innerHTML = `<thead><tr><th></th>${sizes.map((s) => `<th>${usd(s, 0)}</th>`).join("")}</tr></thead><tbody>${qrows.join("")}</tbody>`;

  // Pools
  const d = v.pools.dispersion;
  $("#d-disp").textContent = (d.spread != null
    ? `${d.pools} active pools ($50k+ liquidity, $25k+ daily volume) disagree by ${pct(d.spread, 2, false)} (${usd(d.low)} – ${usd(d.high)}).`
    : "Fewer than two active pools to compare.")
    + (d.stale_far ? ` ${d.stale_far} deep but idle pool${d.stale_far > 1 ? "s sit" : " sits"} more than 1% away: a stale price, not a real one.` : "");
  $("#d-pools").innerHTML = `<thead><tr><th>Pool</th><th>DEX</th><th>Price</th><th>Liquidity</th><th>24h vol</th></tr></thead><tbody>${
    v.pools.pools.slice(0, 8).map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.dex)}</td><td>${usd(p.price)}</td><td>${usd(p.reserve_usd, 0)}</td><td>${usd(p.volume_24h, 0)}</td></tr>`).join("")
  }</tbody>`;

  // Calibration
  const cal = v.calibration;
  if (!cal || !cal.available) {
    $("#d-calib-note").textContent = cal ? `No history: ${cal.reason}` : "No listed share, so no history to test against.";
  } else {
    const srcs = (cal.sources || [cal.pool]).map((p) => `${esc(p.name)} (${esc(p.dex)})`).join(", ");
    $("#d-calib-note").innerHTML = `Every weekend and market holiday since ${fmtTime(cal.history_from)}: the token's move by a checkpoint (x) against the stock's actual opening gap (y). Hourly median of ${srcs}.`;
    const cps = Object.keys(cal.checkpoints);
    const start = (v.projection && v.projection.checkpoint) || "eve";
    $("#d-cp-tabs").innerHTML = cps.map((cp) => `<button class="tab ${cp === start ? "on" : ""}" data-cp="${cp}" title="${esc(cal.checkpoints[cp])}">${esc(cp)}</button>`).join("");
    document.querySelectorAll("#d-cp-tabs .tab").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("#d-cp-tabs .tab").forEach((x) => x.classList.toggle("on", x === b));
      renderCalib(cal, b.dataset.cp, v);
    }));
    renderCalib(cal, start, v);
  }

  // Risk
  const risk = [];
  (m.issuer_controls || []).forEach((c) => risk.push(`The issuer can ${esc(c)}.`));
  if (m.multiplier_change) {
    const mc = m.multiplier_change;
    risk.push(`Shares per token ${mc.pending ? "will change" : "changed"} from ${mc.from.toFixed(6)} to ${mc.to.toFixed(6)} (${pct(mc.change, 3)}) on ${esc(fmtTime(mc.at))}. Raw token prices jump by that much; fair value moves with it.`);
  }
  risk.push(`${Number(m.supply_tokens).toLocaleString(undefined, { maximumFractionDigits: 0 })} tokens on Solana = ${Number(m.supply_shares).toLocaleString(undefined, { maximumFractionDigits: 0 })} shares.`);
  const h = v.holders;
  if (h && h.available) {
    let line = `Concentration (top 20 holders): the largest non-issuer wallet holds ${pct(h.largest_other, 1, false)}, the ten largest ${pct(h.top10_other, 1, false)}.`;
    if (h.issuer_share > 0) line += ` Addresses that are authorities on the mint hold ${pct(h.issuer_share, 1, false)}.`;
    if (h.pool_share > 0) line += ` Labelled liquidity pools hold ${pct(h.pool_share, 1, false)}.`;
    risk.push(line + " A few large holders selling into thin weekend pools can move the token far from fair value.");
  }
  if (closed) risk.push("While the market is shut, arbitrage with the real share stops: the token can drift far from where the stock will open, and liquidity is thinner.");
  $("#d-risk").innerHTML = risk.map((r) => `<li>${r}</li>`).join("");

  // Solana Action: the same check as a shareable Blink with sell buttons the holder signs.
  const actionUrl = `${location.origin}/api/actions/check/${encodeURIComponent(a.symbol)}`;
  $("#d-blink").innerHTML = `<a href="https://dial.to/?action=solana-action:${encodeURIComponent(actionUrl)}" target="_blank" rel="noopener">Open as a Blink</a>
    · <code>solana-action:${esc(actionUrl)}</code><br>
    <span class="muted">Shows this check with "Sell 25% / 50% / 100% to USDC" buttons. The swap is built by Jupiter for your wallet and only goes through if you sign it. Needs a public URL (it works on the hosted demo, not on localhost).</span>`;
}

// The weekend decision: sell now (live Jupiter quote) or wait for the open (calibrated range)?
// Above this price impact at $10k, a weekend reading means nothing (the cost dwarfs the effect).
const THIN_IMPACT = 0.02;

function decisionPanel(v) {
  const pr = v.projection, ref = v.reference, cal = v.calibration, c = cal.calibration[pr.checkpoint];
  const sells = v.quotes.filter((q) => q.side === "sell" && q.available && q.cost_vs_fair != null);
  const rows = sells.map((q) => {
    const now = -q.cost_vs_fair; // proceeds vs last close × multiplier, after this size's price impact
    // Same size sold at the open pays the same impact (conservative: liquidity is usually better then).
    const impact = Math.max(0, q.cost_vs_onchain_mid ?? 0);
    const atOpen = (g) => (1 + g) * (1 - impact) - 1;
    const wExp = atOpen(pr.expected_gap), wLo = atOpen(pr.low_gap), wHi = atOpen(pr.high_gap);
    const adv = (1 + wExp) / (1 + now) - 1;
    const lo = (1 + wLo) / (1 + now) - 1, hi = (1 + wHi) / (1 + now) - 1;
    return { size: q.usd_size, now, wExp, wLo, wHi, adv, lo, hi, impact };
  });
  const ten = rows.find((r) => r.size === 10000) || rows[0];
  let verdict = "";
  const seen = pr.max_abs_move_seen;
  if (ten && ten.impact > THIN_IMPACT) {
    verdict = `<b>No reading: liquidity is too thin.</b> Selling $10k now would move the pool price by ${pct(ten.impact, 1, false)}, which swamps any weekend effect. Check smaller sizes, or the pools below.`;
  } else if (ten && seen != null && Math.abs(pr.move_since_close) > seen) {
    verdict = `<b>No reading: this move is outside history.</b> The token has moved ${pct(pr.move_since_close, 1)} since the close; the largest move at this point in ${c.n} past breaks was ${pct(seen, 1, false)}, so the fit would be extrapolating.`;
  } else if (ten) {
    verdict = ten.lo > 0 ? `<b class="pos">History favours waiting for the open</b>: about ${pct(ten.adv)} more on $10k, and the 68% range stays above zero.`
      : ten.hi < 0 ? `<b class="neg">History favours selling now</b>: waiting is expected to get ${pct(ten.adv)} on $10k, and the 68% range stays below zero.`
      : `<b>Too close to call</b>: waiting is expected to get ${pct(ten.adv)} on $10k, but the 68% range runs from ${pct(ten.lo)} to ${pct(ten.hi)}.`;
    verdict += ` <span class="muted">A reading of past weekends, not advice: sample sizes and ranges are below.</span>`;
  }
  const h = pr.history || {};
  const bucket = { after_drop: `after the token fell ${pct(cal.wait[pr.checkpoint].threshold, 0, false)}+ by this point`, after_rise: `after the token rose ${pct(cal.wait[pr.checkpoint].threshold, 0, false)}+ by this point`, all: "at this point" }[h.bucket] || "";
  const hist = h.n ? `For this token, in ${h.n} past weekends and holidays ${bucket}, selling ~30 minutes after the open (pool price) beat selling at this point ${pct(h.wait_better, 0, false)} of the time (typical difference ${pct(h.median)}, average ${pct(h.mean)}${h.ci95 ? `, 95% CI ${pct(h.ci95[0])} to ${pct(h.ci95[1])}` : ""}), before trading costs.${h.n < 15 ? " That is a small sample: treat it as a hint." : ""}` : "";
  const table = `<table class="compact decision"><thead><tr><th>Sell</th><th title="vs the ${esc(ref.last_close_session)} close × multiplier">Now</th><th>At the open<br><span class="muted">expected, 68% range, same impact</span></th><th>Waiting gets</th></tr></thead><tbody>${
    rows.map((r) => `<tr><td>${usd(r.size, 0)}</td><td class="${cls(r.now)}">${pct(r.now)}</td><td>${pct(r.wExp)}<br><span class="muted">${pct(r.wLo)} to ${pct(r.wHi)}</span></td>${r.impact > THIN_IMPACT ? `<td class="muted" title="price impact ${pct(r.impact, 1, false)}">too thin</td>` : `<td class="${cls(r.adv)}"><b>${pct(r.adv)}</b></td>`}</tr>`).join("")
  }</tbody></table>`;
  return `<div class="big">Sell ${esc(v.asset.symbol)} now, or wait for ${esc(ref.ticker)}'s open?</div>
    <div class="why">${verdict}</div>
    ${table}
    <div class="why">"Now" is a live Jupiter quote for your size against ${esc(ref.ticker)}'s ${usd(ref.last_close)} close × ${v.mint.multiplier.toFixed(5)} shares per token: it includes the token's ${pct(pr.move_since_close)} move and the price impact.
    "At the open" is the opening gap expected from the token's move, fitted on past breaks at the same point (${esc(cal.checkpoints[pr.checkpoint])}), minus the same price impact as selling now (so impact cancels in "Waiting gets"; it still changes the dollars you receive); that range held in ${pct(pr.band_coverage_in_history, 0, false)} of ${c.n} breaks out-of-sample. ${hist}</div>`;
}

// Weekdays: show what the weekend panel said last weekend, next to what actually happened.
function replayCard(v) {
  const r = v.calibration.replay, ref = v.reference;
  const rows = ["eve", "open-1h"].filter((k) => r[k]).map((k) => {
    const x = r[k];
    const short = { eve: "Eve 22:00", "open-1h": "Open −1h" }[k];
    return `<tr><td title="${esc(v.calibration.checkpoints[k])}">${short}<br><span class="muted">token </span><span class="${cls(x.move)}">${pct(x.move)}</span></td>
      <td>${pct(x.expected_gap)}<br><span class="muted">${pct(x.low_gap, 1).replace("%", "")} to ${pct(x.high_gap, 1)}</span></td>
      <td class="${cls(x.actual_gap)}"><b>${pct(x.actual_gap)}</b> ${x.inside_band ? "✓" : "✗"}</td>
      <td class="${cls(x.wait_actual)}">${pct(x.wait_actual)}</td></tr>`;
  });
  if (!rows.length) return "";
  const any = r.eve || r["open-1h"];
  return `<div class="replay"><div class="why"><b>Last weekend, replayed</b> (${esc(any.last_session)} close → ${esc(any.next_session)} open). The fit used only earlier weekends (${any.fit_n}), so this is what the desk would have told you at the time:</div>
    <table class="compact decision"><thead><tr><th>Checked</th><th>Desk said ${esc(ref.ticker)} opens</th><th>It opened</th><th title="selling ~30 min after the open vs selling at this point (pool prices)">Wait got</th></tr></thead><tbody>${rows.join("")}</tbody></table>
    <div class="why">✓ / ✗: the real open landed inside / outside the desk's 68% range. "Wait got": selling ~30 minutes after the open instead of at that point (pool prices, before costs). The weekend panel (sell now vs wait, with live quotes) appears here automatically from Friday's close to Monday's open.</div></div>`;
}

function renderCalib(cal, cp, v) {
  const c = cal.calibration[cp];
  const pts = cal.breaks.filter((b) => !b.excluded).map((b) => ({ x: b[cp], y: b.gap, label: `${b.last_session} → ${b.next_session}` })).filter((p) => p.x != null);
  $("#d-scatter").innerHTML = scatter(pts, c, v.projection && v.projection.checkpoint === cp ? v.projection.move_since_close : null);
  const f = (x, d = 2) => (x == null ? "—" : x.toFixed(d));
  $("#d-stats").innerHTML = c.n < 4 ? `<p class="muted">Only ${c.n} breaks so far: too few to say anything.</p>` : `
    <dl class="stats">
      <dt>Breaks tested</dt><dd>${c.n}${c.excluded ? ` <span class="muted">(${c.excluded} dropped: pool more than 5% off the share at the close)</span>` : ""}</dd>
      <dt>Same direction</dt><dd>${pct(c.hit_rate, 0, false)} of ${c.hit_n} moves ≥0.3% (95% CI ${c.hit_ci ? pct(c.hit_ci[0], 0, false) + "–" + pct(c.hit_ci[1], 0, false) : "—"})</dd>
      <dt>Correlation</dt><dd>${f(c.corr)}</dd>
      <dt>Gap ≈</dt><dd>${f(c.beta)} × token move ${c.intercept >= 0 ? "+" : "−"} ${pct(Math.abs(c.intercept), 2, false)}</dd>
      <dt>Avg miss: assume flat open</dt><dd>${pct(c.mae_zero, 2, false)}</dd>
      <dt>Avg miss: take token at face value</dt><dd>${pct(c.mae_token, 2, false)}</dd>
      <dt>Avg miss: fitted (out-of-sample)</dt><dd><b>${pct(c.mae_model_loo, 2, false)}</b></dd>
      <dt>68% band held</dt><dd>${pct(c.band_coverage, 0, false)} of breaks (out-of-sample)</dd>
    </dl>
    <p class="note">${verdict(c)} The line is a median fit (Theil–Sen), so one wild weekend cannot drag it.
    Out-of-sample means each break was predicted by a fit that never saw it.</p>`;
}

function verdict(c) {
  if (c.mae_model_loo == null) return "";
  const gain = 1 - Math.min(c.mae_model_loo, c.mae_token) / c.mae_zero;
  if (gain > 0.3) return `<b>Useful:</b> at this point the token cuts the average miss on the opening price by ${pct(gain, 0, false)} versus assuming a flat open.`;
  if (gain > 0.08) return `<b>A weak hint:</b> the token cuts the average miss by only ${pct(gain, 0, false)} versus assuming a flat open.`;
  return "<b>Not informative yet:</b> at this point the token does no better than assuming a flat open.";
}

function scatter(pts, c, liveX) {
  if (!pts.length) return '<p class="muted">No data.</p>';
  const W = 460, H = 320, P = 44;
  // Robust limits: 97th percentile, so one +33% weekend does not flatten every other point.
  const lim = (arr) => {
    const s = arr.map(Math.abs).sort((a, b) => a - b);
    return Math.max(0.005, s[Math.min(s.length - 1, Math.floor(0.97 * s.length))]) * 1.15;
  };
  const lx = lim(pts.map((p) => p.x).concat(liveX != null ? [liveX] : [])), ly = lim(pts.map((p) => p.y));
  const clamp = (v, m) => Math.max(-m, Math.min(m, v));
  const sx = (x) => P + ((clamp(x, lx) + lx) / (2 * lx)) * (W - 2 * P), sy = (y) => H - P - ((clamp(y, ly) + ly) / (2 * ly)) * (H - 2 * P);
  let g = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Token move by checkpoint vs actual opening gap">`;
  g += `<line x1="${sx(-lx)}" y1="${sy(0)}" x2="${sx(lx)}" y2="${sy(0)}" stroke="var(--line)"/><line x1="${sx(0)}" y1="${sy(-ly)}" x2="${sx(0)}" y2="${sy(ly)}" stroke="var(--line)"/>`;
  const m = Math.min(lx, ly);
  g += `<line x1="${sx(-m)}" y1="${sy(-m)}" x2="${sx(m)}" y2="${sy(m)}" stroke="var(--muted)" stroke-dasharray="3 4" opacity="0.5"><title>one-for-one</title></line>`;
  if (c.beta != null) {
    const xa = Math.max(-lx, (-ly - c.intercept) / (c.beta || 1e-9)), xb = Math.min(lx, (ly - c.intercept) / (c.beta || 1e-9));
    const [x0, x1] = c.beta > 0 ? [xa, xb] : [-lx, lx];
    g += `<line x1="${sx(x0)}" y1="${sy(c.beta * x0 + c.intercept)}" x2="${sx(x1)}" y2="${sy(c.beta * x1 + c.intercept)}" stroke="var(--accent)" stroke-width="2"/>`;
  }
  let clipped = 0;
  pts.forEach((p) => {
    const same = Math.sign(p.x) === Math.sign(p.y);
    const out = Math.abs(p.x) > lx || Math.abs(p.y) > ly;
    if (out) clipped++;
    const col = same ? "var(--good)" : "var(--bad)";
    g += `<circle cx="${sx(p.x)}" cy="${sy(p.y)}" r="4.5" fill="${out ? "none" : col}" stroke="${col}" stroke-width="${out ? 2 : 0}" opacity="0.8"><title>${esc(p.label)}: token ${pct(p.x)}, gap ${pct(p.y)}${out ? " (off the chart, drawn at the edge)" : ""}</title></circle>`;
  });
  if (liveX != null) {
    g += `<line x1="${sx(liveX)}" y1="${sy(-ly)}" x2="${sx(liveX)}" y2="${sy(ly)}" stroke="var(--warn)" stroke-width="2"/><text x="${sx(liveX) + 4}" y="${P - 8}">now ${pct(liveX)}</text>`;
  }
  g += `<text x="${sx(-lx)}" y="${sy(0) + 14}">${pct(-lx, 1)}</text><text x="${sx(lx)}" y="${sy(0) + 14}" text-anchor="end">${pct(lx, 1)}</text>`;
  g += `<text x="${sx(0) + 4}" y="${sy(ly) + 4}">${pct(ly, 1)}</text><text x="${sx(0) + 4}" y="${sy(-ly)}">${pct(-ly, 1)}</text>`;
  g += `<text x="${W / 2}" y="${H - 8}" text-anchor="middle">token move by checkpoint →</text>`;
  g += `<text x="12" y="${H / 2}" transform="rotate(-90 12 ${H / 2})" text-anchor="middle">actual opening gap →</text>`;
  if (clipped) g += `<text x="${P}" y="${P - 10}">${clipped} beyond the edge (hollow)</text>`;
  return g + "</svg>";
}

// ------------------------------------------------------------ wallet

async function loadWallet(addr) {
  $("#wallet-out").innerHTML = '<p class="muted">Reading balances from Solana…</p>';
  try {
    const w = await api(`/api/wallet/${encodeURIComponent(addr)}`);
    if (!w.positions.length) {
      $("#wallet-out").innerHTML = `<p class="muted">No xStocks from this list in ${esc(addr.slice(0, 4))}…${esc(addr.slice(-4))}.</p>`;
      return;
    }
    const rows = w.positions.map((p) => `<tr>
      <td><b>${esc(p.symbol)}</b></td><td>${p.tokens.toFixed(4)}</td><td>${p.shares.toFixed(4)}</td>
      <td title="${esc(p.reference_basis || "")}">${usd(p.value_at_reference)}</td><td>${usd(p.value_now)}</td>
      <td class="${cls(p.vs_reference)}">${pct(p.vs_reference)}</td>
      <td>${usd(p.exit_now_usdc)}</td><td class="${p.exit_cost > 0.003 ? "neg" : ""}">${bps(p.exit_cost)}</td>
      <td>${controlChips(p.issuer_controls)}</td></tr>`);
    $("#wallet-out").innerHTML = `<div class="table-wrap"><table><thead><tr><th>Token</th><th>Tokens</th><th>Shares</th><th>At ${w.clock.is_open ? "share price" : "last close"}</th><th>At token price</th><th>Token vs share</th><th>Sell all now gets</th><th>Exit cost</th><th>Issuer can</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>
      <p class="note">Total at token prices: <b>${usd(w.total_value_now)}</b>. Shares = tokens × multiplier read from each mint.</p>`;
  } catch (e) {
    $("#wallet-out").innerHTML = `<p class="err">${esc(e.message)}</p>`;
  }
}

$("#connect").addEventListener("click", async () => {
  const provider = window.phantom?.solana || window.solana;
  if (!provider) {
    $("#wallet-out").innerHTML = '<p class="muted">No Solana wallet found in this browser. Install Phantom, or paste an address.</p>';
    return;
  }
  try {
    const res = await provider.connect();
    const addr = res.publicKey.toString();
    $("#addr").value = addr;
    loadWallet(addr);
  } catch (e) {
    $("#wallet-out").innerHTML = `<p class="err">Wallet connection cancelled.</p>`;
  }
});
$("#lookup").addEventListener("click", () => { const a = $("#addr").value.trim(); if (a) loadWallet(a); });
$("#addr").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#lookup").click(); });
$("#d-close").addEventListener("click", () => $("#detail").classList.add("hidden"));

api("/api/overview").then(renderOverview).catch((e) => {
  $("#overview tbody").innerHTML = `<tr><td colspan="7" class="err">Could not load market data: ${esc(e.message)}</td></tr>`;
});

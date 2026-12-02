/* ✎ JOURNAL view (core/journal.py, /api/journal/*): your own wallets -> trades -> PnL. Public addresses only:
   the app never asks for a private key or seed phrase and refuses to save anything that looks like one.
   Every number here is computed by the server from your real swaps. */
(() => {
  const J = { on: false, trades: [], sum: null, filter: "all", q: "", open: null, timer: null, period: "7d", pnl: null };
  const sol = (v, d = 3) => v == null ? "—" : (v > 0 ? "+" : "") + (+v).toFixed(d);
  const solAbs = (v, d = 3) => v == null ? "—" : (+v).toFixed(d);
  const pct = (v) => v == null ? "—" : (v > 0 ? "+" : "") + (+v).toFixed(1) + "%";
  const money = (v) => v == null ? "—" : "$" + (v >= 1e6 ? (v / 1e6).toFixed(2) + "M" : v >= 1e3 ? (v / 1e3).toFixed(1) + "k" : Math.round(v));
  const cls = (v) => v == null ? "" : v > 0 ? "jn-up" : v < 0 ? "jn-dn" : "";
  const dur = (s) => s == null ? "—" : s < 60 ? s + "s" : s < 3600 ? Math.round(s / 60) + "m" : s < 86400 ? (s / 3600).toFixed(1) + "h" : (s / 86400).toFixed(1) + "d";
  const when = (ts) => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "—";
  const short = (a) => a ? a.slice(0, 4) + "…" + a.slice(-4) : "";

  async function send(url, method, body) {
    const pw = await adminPw(); if (pw === null) return null;
    const r = await fetch(url, { method, headers: { "content-type": "application/json", "x-admin-password": pw }, body: body ? JSON.stringify(body) : undefined });
    const out = await r.json().catch(() => ({}));
    if (!r.ok) { alert(r.status === 403 ? "Wrong admin password." : (out.detail || "Request failed (" + r.status + ")")); if (r.status === 403) ADMIN_PW = ""; return null; }
    return out;
  }

  function mount() {
    if ($("#journal").dataset.ready) return;
    $("#journal").dataset.ready = 1;
    $("#journal").innerHTML = `
      <header class="dk-top">
        <div class="dk-brand"><i></i><b>TRENCH</b> <span>Journal</span></div>
        <div class="dk-title"><b>TRENCH JOURNAL / YOUR TRADES</b><span>read-only · public wallet addresses only · every number computed from your real swaps</span></div>
        <div class="dk-ctl"><button class="dk-btn" id="jn-sync">↻ SYNC NOW</button></div>
      </header>
      <section class="jn-main">
        <div class="dk-col">
          <div class="dk-card"><div class="dk-h">WALLETS <i>merged into one journal · moves between them are ignored</i></div>
            <div id="jn-wallets"></div>
            <form id="jn-add" class="jn-add" autocomplete="off">
              <input name="address" placeholder="public wallet address" spellcheck="false">
              <input name="label" placeholder="label (optional)" maxlength="40">
              <button class="dk-btn">+ ADD</button>
            </form>
            <div class="jn-safe">🔒 Only your <b>public address</b>. Never paste a private key or seed phrase here or anywhere: the app refuses them.</div>
          </div>
          <div class="dk-card"><div class="dk-h">SUMMARY <i>closed trades · net of every fee</i></div><div id="jn-sum"></div></div>
        </div>
        <div class="dk-col jn-wide">
          <div class="dk-card jn-crit"><div class="dk-h">CRITIQUE <i>what's going wrong, from your own trades · click a coin to see the trade</i><em id="jn-cn"></em></div>
            <div id="jn-crit"></div></div>
          <div class="dk-card"><div class="dk-h jn-ph">PNL <i>realized, counted when each sell happened · net of every fee</i>
              <span class="kl-tabs jn-per" id="jn-per">${["1d", "7d", "30d"].map(p => `<button data-p="${p}" aria-selected="${p === "7d"}">${p.toUpperCase()}</button>`).join("")}</span></div>
            <div id="jn-pnl"></div></div>
          <div class="dk-card"><div class="dk-h">TRADES <i>one row = one position: every buy and sell of a coin until it was closed</i><em id="jn-n"></em></div>
            <div class="jn-bar"><span class="kl-tabs" id="jn-f">${["all", "open", "closed", "wins", "losses"].map(f => `<button data-f="${f}" aria-selected="${f === "all"}">${f.toUpperCase()}</button>`).join("")}</span>
              <input id="jn-q" placeholder="search coin / mint" spellcheck="false"></div>
            <div id="jn-list" class="jn-list"></div>
          </div>
        </div>
      </section>
      <dialog id="jn-dlg" class="jn-dlg"><div id="jn-detail"></div></dialog>`;
    $("#jn-sync").onclick = async () => { const r = await send("/api/journal/sync", "POST"); if (r) { $("#jn-sync").textContent = r.busy ? "… SYNCING" : "↻ SYNCING…"; setTimeout(load, 2500); } };
    $("#jn-add").onsubmit = async (e) => {
      e.preventDefault();
      const f = e.target, a = f.address.value.trim();
      if (!a) return;
      const r = await send("/api/journal/wallets", "POST", { address: a, label: f.label.value });
      f.address.value = ""; // never keep what was typed, whatever it was
      if (r) { f.label.value = ""; load(); setTimeout(load, 4000); }
    };
    document.querySelectorAll("#jn-per button").forEach(b => b.onclick = () => {
      J.period = b.dataset.p; document.querySelectorAll("#jn-per button").forEach(x => x.setAttribute("aria-selected", x === b)); loadPnl();
    });
    document.querySelectorAll("#jn-f button").forEach(b => b.onclick = () => {
      J.filter = b.dataset.f; document.querySelectorAll("#jn-f button").forEach(x => x.setAttribute("aria-selected", x === b)); loadTrades();
    });
    let t; $("#jn-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { J.q = e.target.value.trim(); loadTrades(); }, 250); };
    $("#jn-dlg").onclick = (e) => { if (e.target.id === "jn-dlg") $("#jn-dlg").close(); };
  }

  function renderWallets(ws) {
    $("#jn-wallets").innerHTML = ws.length ? ws.map(w => `<div class="jn-w">
        <div><b>${esc(w.label || short(w.address))}</b><code title="${esc(w.address)}">${esc(short(w.address))}</code></div>
        <span>${w.swaps || 0} swaps · ${w.backfill_done ? "full history ✓" : `<i class="jn-warn">loading older history…</i>`}${w.oldest_ts ? ` · back to <b class="jn-back">${esc(new Date(w.oldest_ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" }))}</b>` : ""} · ${w.synced_ts ? "synced " + when(w.synced_ts) : "not synced yet"}</span>
        ${w.last_error ? `<span class="jn-err">⚠ sync failed: ${esc(w.last_error)}</span>` : ""}
        <button class="jn-x" data-a="${esc(w.address)}" title="remove this wallet and its trades">✕</button></div>`).join("")
      : `<div class="jn-empty">Add a wallet to start. History is read from the chain (needs a Helius key in ⚙ SETTINGS).</div>`;
    document.querySelectorAll("#jn-wallets .jn-x").forEach(b => b.onclick = async () => {
      if (!confirm("Remove this wallet from the journal? Its trades are recomputed without it.")) return;
      if (await send("/api/journal/wallets/" + encodeURIComponent(b.dataset.a), "DELETE")) load();
    });
  }

  function renderSummary(s) {
    const cell = (k, v, c = "") => `<div class="jn-c"><i>${k}</i><b class="${c}">${v}</b></div>`;
    const curve = (s.curve || []).map(p => p[1]);
    let spark = "";
    if (curve.length > 1) {
      const lo = Math.min(0, ...curve), hi = Math.max(0, ...curve), W = 300, H = 56, rng = hi - lo || 1;
      const pts = curve.map((v, i) => `${(i / (curve.length - 1) * W).toFixed(1)},${(H - (v - lo) / rng * H).toFixed(1)}`).join(" ");
      const zero = (H - (0 - lo) / rng * H).toFixed(1);
      spark = `<svg class="jn-spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="0" x2="${W}" y1="${zero}" y2="${zero}" stroke="#333"/><polyline points="${pts}" fill="none" stroke="${curve[curve.length - 1] >= 0 ? "#7ee2a8" : "#ff8fb1"}" stroke-width="1.5"/></svg><div class="jn-sub">cumulative realized PnL (SOL), trade by trade</div>`;
    }
    $("#jn-sum").innerHTML = `<div class="jn-grid">
      ${cell("REALIZED", sol(s.realized_sol) + " SOL", cls(s.realized_sol))}
      ${cell("IN USD", s.realized_usd == null ? "—" : (s.realized_usd >= 0 ? "+$" : "-$") + Math.abs(s.realized_usd).toFixed(0), cls(s.realized_usd))}
      ${cell("WIN RATE", s.win_rate == null ? "—" : s.win_rate + "%")}
      ${cell("TRADES", `${s.closed} closed · ${s.open} open`)}
      ${cell("AVG WIN", sol(s.avg_win_sol), "jn-up")}
      ${cell("AVG LOSS", sol(s.avg_loss_sol), "jn-dn")}
      ${cell("PER TRADE", sol(s.expectancy_sol), cls(s.expectancy_sol))}
      ${cell("FEES PAID", solAbs(s.fees_sol) + " SOL")}
    </div>${spark}
    ${s.orphans && s.orphans.count ? `<div class="jn-note">${s.orphans.count} sells (${solAbs(s.orphans.sol)} SOL) have no buy in the loaded history yet, so they're left out instead of guessed. They resolve as the backfill reaches older trades.</div>` : ""}`;
  }

  function row(t) {
    const m = t.market || {};
    return `<button class="jn-row" data-id="${esc(t.id)}">
      ${coinImg(t.image, t.symbol, false, t.mint)}
      <span class="jn-coin"><b>$${esc(t.symbol || short(t.mint))}</b><i>${esc(when(t.first_ts))} · ${t.buys}b/${t.sells}s · ${dur(t.hold_s)}</i></span>
      <span class="jn-num"><i>IN</i>${solAbs(t.invested_sol)}</span>
      <span class="jn-num"><i>MC IN</i>${money(m.entry_mcap)}</span>
      <span class="jn-num"><i>MC OUT</i>${t.status === "open" ? "open" : money(m.exit_mcap)}</span>
      <span class="jn-num ${cls(t.realized_sol)}"><i>PNL</i>${t.sells ? sol(t.realized_sol) : "—"}</span>
      <span class="jn-num ${cls(t.roi_pct)}"><i>ROI</i>${t.sells ? pct(t.roi_pct) : "—"}</span>
      <span class="jn-tag ${t.status === "open" ? "jn-open" : t.win ? "jn-win" : "jn-loss"}">${t.status === "open" ? "OPEN" : t.win ? "WIN" : "LOSS"}</span>
      ${(t.flags || []).length ? `<span class="jn-flags">${t.flags.map(f => `<i class="${f.tone === "good" ? "jn-fg" : "jn-fb"}">${esc(f.title)}</i>`).join("")}</span>` : ""}
    </button>`;
  }

  function renderTrades() {
    $("#jn-n").textContent = J.trades.length + " trades";
    $("#jn-list").innerHTML = J.trades.length ? J.trades.map(row).join("") : `<div class="jn-empty">No trades${J.filter !== "all" || J.q ? " match" : " yet"}.</div>`;
    document.querySelectorAll("#jn-list .jn-row").forEach(b => b.onclick = () => openTrade(b.dataset.id));
  }

  function reviewHtml(t) {
    const r = t.review; if (!r) return "";
    const f = r.facts, extra = [];
    if (f.after_exit_x != null) extra.push(`24h after you sold: peak ${money(f.max_mcap_after_24h)} (${f.after_exit_x}x your exit)`);
    if (f.peak_capture_pct != null) extra.push(`you sold at ${f.peak_capture_pct}% of the high while you held`);
    if (f.max_drawdown_pct > 0) extra.push(`worst point while held: -${f.max_drawdown_pct}% from entry`);
    if (f.coin_real === true) extra.push("coin passed Trench Scope's REAL checks");
    if (f.coin_real == null) extra.push("coin not checked for fakes yet");
    return `<div class="jn-rev"><div class="dk-h">REVIEW <i>${esc(r.verdict)}</i></div>
      ${r.ai ? `<div class="jn-coach"><b>COACH</b> <i>Claude, from this trade's numbers only</i><p>${cite(r.ai, { [t.id]: t.symbol })}</p></div>` : ""}
      ${r.notes.length ? r.notes.map(n => `<div class="jn-n ${n.tone === "good" ? "jn-ngood" : "jn-nbad"}"><b>${esc(n.title)}</b><span>${esc(n.text)}</span></div>`).join("")
        : `<div class="jn-note">No mistakes the rules can see on this one.</div>`}
      ${extra.length ? `<div class="jn-sub" style="margin-top:6px">${extra.map(esc).join(" · ")}</div>` : ""}</div>`;
  }

  async function openTrade(id) {
    const t = await fetch("/api/journal/trades/" + id).then(r => r.ok ? r.json() : null).catch(() => null);
    if (!t) return;
    const m = t.market || {};
    const cell = (k, v, c = "") => `<div class="jn-c"><i>${k}</i><b class="${c}">${v}</b></div>`;
    $("#jn-detail").innerHTML = `<div class="jn-dh">${coinImg(t.image, t.symbol, true, t.mint)}<div><h3>$${esc(t.symbol || "?")} <span>${esc(t.name || "")}</span></h3>
        <code>${esc(t.mint)}</code><div class="jn-sub">trade ${esc(t.id)} · ${t.status.toUpperCase()} · wallets: ${t.wallets.map(short).map(esc).join(", ")}</div></div>
        <button class="jn-x" onclick="this.closest('dialog').close()">✕</button></div>
      <div class="jn-grid">
        ${cell("INVESTED", solAbs(t.invested_sol) + " SOL")}${cell("RETURNED", solAbs(t.returned_sol) + " SOL")}
        ${cell("REALIZED", sol(t.realized_sol) + " SOL", cls(t.realized_sol))}${cell("ROI", pct(t.roi_pct), cls(t.roi_pct))}
        ${cell("HELD", dur(t.hold_s))}${cell("FEES + TIPS", solAbs(t.fees_sol, 4) + " SOL")}
        ${cell("ENTRY MC", money(m.entry_mcap))}${cell("EXIT MC", money(m.exit_mcap))}
        ${cell("MAX MC WHILE HELD", money(m.max_mcap_hold))}${cell("SIZE / WALLET", m.size_pct_wallet == null ? "—" : m.size_pct_wallet + "%")}
        ${cell("BEST X FROM ENTRY", m.max_x_from_entry == null ? "—" : m.max_x_from_entry + "x")}${cell("PEAK VS YOUR EXIT", m.left_on_table_x == null ? "—" : m.left_on_table_x + "x")}
      </div>
      ${reviewHtml(t)}
      ${t.status === "open" ? `<div class="jn-note">Still holding ${(+t.open_tokens).toLocaleString(undefined, { maximumFractionDigits: 0 })} tokens · cost left ${solAbs(t.cost_left_sol)} SOL. PnL counts only what's been sold.</div>` : ""}
      ${t.received_free ? `<div class="jn-note">${(+t.received_free).toLocaleString(undefined, { maximumFractionDigits: 0 })} tokens arrived free (airdrop / transfer in), at zero cost.</div>` : ""}
      ${t.sent_out_cost ? `<div class="jn-note">Tokens costing ${solAbs(t.sent_out_cost)} SOL were sent to a wallet that isn't yours: left at cost, no PnL.</div>` : ""}
      <div class="dk-h" style="margin-top:12px">SWAPS <i>each one on-chain · SOL is net of the network fee, priority fee and tips</i></div>
      <table class="jn-tbl"><tr><th>time</th><th>side</th><th>tokens</th><th>SOL</th><th>price (SOL)</th><th>fee+tip</th><th>via</th><th>wallet</th><th></th></tr>
      ${t.swaps.map(s => `<tr><td>${esc(when(s.ts))}</td><td class="${s.side === "buy" ? "jn-up" : s.side === "sell" ? "jn-dn" : ""}">${esc(s.side)}</td>
        <td>${(+s.tokens).toLocaleString(undefined, { maximumFractionDigits: 0 })}</td><td>${solAbs(s.sol, 4)}</td>
        <td>${s.price_sol ? (+s.price_sol).toExponential(3) : "—"}</td><td>${solAbs((s.fee_sol || 0) + (s.tip_sol || 0), 5)}</td>
        <td>${esc(s.source || "")}</td><td>${esc(short(s.wallet))}</td>
        <td>${String(s.sig).startsWith("demo") ? "" : `<a href="https://solscan.io/tx/${encodeURIComponent(s.sig)}" target="_blank" rel="noopener">tx ↗</a>`}</td></tr>`).join("")}</table>`;
    $("#jn-dlg").showModal();
  }

  // ---- CRITIQUE: mistakes that cost you, patterns, coach (every claim links to the trades behind it) -------
  const chip = (id, syms) => `<button class="jn-chip" data-id="${esc(id)}">$${esc((syms || {})[id] || id.slice(0, 6))}</button>`;
  const chips = (ids, syms, max = 6) => ids.slice(0, max).map(i => chip(i, syms)).join("") + (ids.length > max ? `<span class="jn-more">+${ids.length - max}</span>` : "");
  const cite = (txt, syms) => esc(txt).replace(/\[trade:\s*([0-9a-f]{6,16})\]/g, (_, id) => chip(id, syms));
  function renderCrit(c) {
    const syms = c.symbols || {};
    const tot = c.mistakes.reduce((a, m) => a + (m.pnl_sol < 0 ? m.pnl_sol : 0), 0);
    $("#jn-cn").textContent = c.mistakes.length ? `${c.mistakes.reduce((a, m) => a + m.trades, 0)} mistakes found` : "";
    const coach = c.ai ? `<div class="jn-coach"><b>COACH</b> <i>Claude, from the numbers below only</i>${c.ai.split("\n").filter(Boolean).map(l => `<p>${cite(l.replace(/^[-•]\s*/, ""), syms)}</p>`).join("")}</div>`
      : c.template.length ? `<div class="jn-coach"><b>BIGGEST LEAKS</b>${c.template.map(l => `<p>${cite(l, syms)}</p>`).join("")}</div>` : "";
    $("#jn-crit").innerHTML = !c.overall.n ? `<div class="jn-empty">Critiques show up once you have closed trades.</div>` : `${coach}
      ${c.mistakes.length ? `<div class="jn-sec">MISTAKES <i>PnL of the trades that made each one</i></div>
        ${c.mistakes.map(m => `<div class="jn-mis"><span class="jn-mt">${esc(m.title)}</span><b>${m.trades}×</b><b class="${cls(m.pnl_sol)}">${sol(m.pnl_sol)}</b><div>${chips(m.trade_ids, syms)}</div></div>`).join("")}` : `<div class="jn-note">No rule-based mistakes in your closed trades.</div>`}
      <div class="jn-sec">PATTERNS <i>where your results differ from your overall ${c.overall.win_rate}% win rate (${c.overall.n} closed)</i></div>
      ${c.patterns.length ? c.patterns.map(p => `<div class="jn-pat ${p.tone === "good" ? "jn-pgood" : "jn-pbad"}"><span>${p.tone === "good" ? "▲" : "▼"}</span><p>${esc(p.text)}</p><div>${chips(p.trade_ids, syms, 4)}</div></div>`).join("")
        : `<div class="jn-empty">${esc(c.pattern_note || "No bucket of trades stands out from your overall record yet.")}</div>`}`;
    document.querySelectorAll("#jn-crit .jn-chip").forEach(b => b.onclick = () => openTrade(b.dataset.id));
  }
  async function loadCrit() {
    const c = await fetch("/api/journal/critique").then(r => r.json()).catch(() => null);
    if (c) renderCrit(c);
  }

  // ---- PNL chart: bars = PnL per hour (1D) / 6h (7D) / day (30D), line = running total -------------------
  function renderPnl(p) {
    const W = 760, H = 190, padL = 46, padR = 8, padT = 10, padB = 22;
    const xs = p.series, n = xs.length || 1;
    const vals = xs.flatMap(x => [x.pnl, x.cum]);
    let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    if (hi - lo < 1e-9) { hi = 1; lo = -1; }
    const pad = (hi - lo) * 0.08; hi += pad; lo -= pad;
    const y = (v) => padT + (hi - v) / (hi - lo) * (H - padT - padB);
    const bw = (W - padL - padR) / n, x = (i) => padL + i * bw;
    const ticks = [hi, (hi + lo) / 2, lo].map(v => `<text x="${padL - 6}" y="${y(v) + 3}" text-anchor="end">${v.toFixed(Math.abs(hi - lo) < 2 ? 2 : 1)}</text>`).join("");
    const lab = (ts) => { const d = new Date(ts * 1000); return p.period === "1d" ? d.toLocaleTimeString([], { hour: "2-digit", hour12: false }) + "h" : d.toLocaleDateString([], { month: "short", day: "numeric" }); };
    const every = Math.max(1, Math.ceil(n / 8));
    const xl = xs.map((b, i) => i % every === 0 ? `<text x="${x(i) + bw / 2}" y="${H - 6}" text-anchor="middle">${esc(lab(b.ts))}</text>` : "").join("");
    const bars = xs.map((b, i) => b.pnl ? `<rect x="${(x(i) + bw * 0.15).toFixed(1)}" width="${Math.max(1, bw * 0.7).toFixed(1)}" y="${Math.min(y(0), y(b.pnl)).toFixed(1)}" height="${Math.max(1, Math.abs(y(b.pnl) - y(0))).toFixed(1)}" fill="${b.pnl > 0 ? "#7ee2a8" : "#ff8fb1"}" opacity=".55"><title>${esc(lab(b.ts))}: ${sol(b.pnl, 3)} SOL</title></rect>` : "").join("");
    const line = xs.map((b, i) => `${(x(i) + bw / 2).toFixed(1)},${y(b.cum).toFixed(1)}`).join(" ");
    const end = xs.length ? xs[xs.length - 1].cum : 0;
    const cell = (k, v, c = "") => `<div class="jn-c"><i>${k}</i><b class="${c}">${v}</b></div>`;
    const tr = (t) => t ? `<button class="jn-link" data-id="${esc(t.id)}">$${esc(t.symbol || t.mint.slice(0, 4))} ${sol(t.realized_sol)}</button>` : "—";
    $("#jn-pnl").innerHTML = `<div class="jn-grid jn-pgrid">
        ${cell(p.period.toUpperCase() + " PNL", sol(p.realized_sol) + " SOL", cls(p.realized_sol))}
        ${cell("IN USD", (p.realized_usd >= 0 ? "+$" : "-$") + Math.abs(p.realized_usd).toFixed(0), cls(p.realized_usd))}
        ${cell("CLOSED", `${p.closed} · ${p.win_rate == null ? "—" : p.win_rate + "% won"}`)}
        ${cell("BEST", tr(p.best))}${cell("WORST", tr(p.worst))}</div>
      ${p.sells ? `<svg class="jn-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="realized PnL ${esc(p.period)}">
        <g class="jn-ax">${ticks}${xl}</g>
        <line x1="${padL}" x2="${W - padR}" y1="${y(0)}" y2="${y(0)}" stroke="#3a3a3a"/>
        ${bars}
        <polyline points="${line}" fill="none" stroke="${end >= 0 ? "#7ee2a8" : "#ff8fb1"}" stroke-width="1.8" vector-effect="non-scaling-stroke"/>
      </svg><div class="jn-sub">bars = PnL per ${p.period === "1d" ? "hour" : p.period === "7d" ? "6 hours" : "day"} · line = running total over the ${p.period.toUpperCase()} · open bags not counted</div>`
      : `<div class="jn-empty">No sells in the last ${p.period.toUpperCase()}.</div>`}`;
    document.querySelectorAll("#jn-pnl .jn-link").forEach(b => b.onclick = () => openTrade(b.dataset.id));
  }
  async function loadPnl() {
    const p = await fetch("/api/journal/pnl?period=" + J.period).then(r => r.json()).catch(() => null);
    if (p) { J.pnl = p; renderPnl(p); }
  }

  async function loadTrades() {
    const st = { all: "all", open: "open", closed: "closed", wins: "wins", losses: "losses" }[J.filter];
    const d = await fetch(`/api/journal/trades?status=${st}&q=${encodeURIComponent(J.q)}`).then(r => r.json()).catch(() => null);
    if (!d) return;
    J.trades = d.trades || []; renderTrades();
  }
  async function load() {
    const s = await fetch("/api/journal/summary").then(r => r.json()).catch(() => null);
    if (!s) return;
    J.sum = s; renderWallets(s.wallets || []); renderSummary(s);
    $("#jn-sync").textContent = s.busy ? "… SYNCING" : "↻ SYNC NOW";
    loadTrades(); loadPnl(); loadCrit();
  }

  function show(on) {
    J.on = on;
    if (on) { mount(); load(); clearInterval(J.timer); J.timer = setInterval(load, 20000); } else clearInterval(J.timer);
  }
  window.VIEWS.journal = show;
})();

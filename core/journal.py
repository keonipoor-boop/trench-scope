"""TRENCH JOURNAL · phase 1: your wallets -> swaps -> trades -> PnL. Read-only: public addresses only.

NEVER asks for, stores or touches a private key or seed phrase: `add_wallet()` only accepts a public address and refuses
anything shaped like a secret. All numbers are computed here, in code (the AI phases only interpret them).

SWAP     one on-chain swap of one wallet (`parse_tx`, from a Helius enhanced transaction): side, token amount, the SOL (or
         stable) amount net of everything the wallet paid (network fee, priority fee, tips, terminal fees), price, fees shown
         separately, router label. Token transfers are kept as xfer_in / xfer_out with the peer.
TRADE    one position: every buy and sell of one coin across ALL your wallets, from the first buy until it's closed
         (`group_trades`): adds, partial sells, re-entries (a new trade), airdrops (free tokens), transfers between your own
         wallets (ignored), transfers out (leave at cost, no PnL). Running average cost; realized PnL per sell. A position is
         closed when what's left is under `dust_pct` of the most it held. Sells with no position (bought before the loaded
         history) are kept as orphans, never guessed.
ENRICH   in the background, per trade: SOL/USD at each swap (GeckoTerminal SOL/USDC hourly candles), entry / exit market cap,
         max market cap during the hold (token candles), wallet SOL balance before the first buy -> size as % of wallet."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import defaultdict

from core.config import env, get_config
from core.db import get_db
from core.events import log

LAMPORTS = 1_000_000_000
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
STABLES = {USDC, USDT}
JITO = {"96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5", "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
        "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY", "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
        "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh", "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
        "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL", "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT"}
ADDR = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"  # Raydium SOL/USDC: hourly SOL price history


def conf() -> dict:
    c = {"dust_pct": 1.0, "sync_every_s": 120, "forward_pages": 10, "backfill_pages_per_run": 100, "enrich_per_run": 25,
         "min_trade_sol": 0.0005}
    c.update(get_config().get("journal", {}) or {})
    return c


# ---------------------------------------------------------------- storage
def ensure_tables():
    db = get_db()
    db.x("""CREATE TABLE IF NOT EXISTS j_wallets (address TEXT PRIMARY KEY, label TEXT, added_ts INTEGER, oldest_sig TEXT,
            backfill_done INTEGER DEFAULT 0, synced_ts INTEGER, swaps INTEGER DEFAULT 0)""")
    db.x("""CREATE TABLE IF NOT EXISTS j_swaps (wallet TEXT, sig TEXT, ts INTEGER, mint TEXT, side TEXT, tokens REAL, sol REAL,
            quote TEXT, quote_amount REAL, price_sol REAL, fee_sol REAL, tip_sol REAL, source TEXT, peer TEXT, tacct TEXT,
            raw_ref TEXT, PRIMARY KEY (wallet, sig, mint))""")
    db.x("CREATE INDEX IF NOT EXISTS ix_j_swaps_mint ON j_swaps(mint, ts)")
    cols = {r["name"] for r in db.q("PRAGMA table_info(j_wallets)")}
    for col in ("gap_sig TEXT", "oldest_ts INTEGER", "pages INTEGER DEFAULT 0", "last_error TEXT", "error_ts INTEGER"):
        if col.split()[0] not in cols:
            db.x(f"ALTER TABLE j_wallets ADD COLUMN {col}")
    if not db.kv_get("journal_backfill_fix_v2"):
        # v1 stopped the backfill at the first short page (Helius often returns < 100): resume every wallet from where it stopped
        db.x("UPDATE j_wallets SET backfill_done=0")
        db.kv_set("journal_backfill_fix_v2", True)
    db.x("CREATE TABLE IF NOT EXISTS j_trades (id TEXT PRIMARY KEY, mint TEXT, status TEXT, first_ts INTEGER, last_ts INTEGER, data TEXT)")
    db.x("CREATE INDEX IF NOT EXISTS ix_j_trades_ts ON j_trades(first_ts)")
    db.x("CREATE TABLE IF NOT EXISTS j_enrich (trade_id TEXT PRIMARY KEY, ts INTEGER, data TEXT)")
    db.x("CREATE TABLE IF NOT EXISTS j_orphans (wallet TEXT, sig TEXT, mint TEXT, ts INTEGER, sol REAL, tokens REAL, PRIMARY KEY (wallet, sig, mint))")


def looks_secret(text: str) -> bool:
    """A private key / seed phrase: base58 of 64+ bytes, a JSON byte array, or 12/24 words."""
    t = (text or "").strip()
    if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{80,90}", t):
        return True
    if t.startswith("[") and t.count(",") >= 31:
        return True
    words = t.split()
    return len(words) in (12, 15, 18, 21, 24) and all(w.isalpha() and w.islower() for w in words)


def add_wallet(address: str, label: str | None = None) -> dict:
    a = (address or "").strip()
    if looks_secret(a):
        raise ValueError("that looks like a PRIVATE KEY or SEED PHRASE. Never paste those anywhere: only your public wallet address is needed")
    if not ADDR.match(a):
        raise ValueError("not a Solana public address")
    ensure_tables()
    get_db().x("INSERT OR IGNORE INTO j_wallets(address,label,added_ts) VALUES(?,?,?)", (a, (label or "").strip()[:40] or None, int(time.time())))
    if label is not None:
        get_db().x("UPDATE j_wallets SET label=? WHERE address=?", ((label or "").strip()[:40] or None, a))
    return {"address": a}


def remove_wallet(address: str):
    ensure_tables()
    db = get_db()
    db.x("DELETE FROM j_wallets WHERE address=?", (address,))
    db.x("DELETE FROM j_swaps WHERE wallet=?", (address,))
    db.x("DELETE FROM j_orphans WHERE wallet=?", (address,))
    rebuild()


def wallets() -> list[dict]:
    ensure_tables()
    return [dict(r) for r in get_db().q("SELECT * FROM j_wallets ORDER BY added_ts")]


# ---------------------------------------------------------------- parsing (pure)
def parse_tx(t: dict, wallet: str) -> list[dict]:
    """Helius enhanced transaction -> this wallet's swaps / transfers (usually one). Net balance changes, so any router
    (Jupiter, Raydium, Pump.fun, PumpSwap, Meteora, Axiom / Photon / BullX bots) parses the same way."""
    if not t or t.get("transactionError"):
        return []
    deltas, tacct = defaultdict(float), {}
    sol = 0.0
    for a in t.get("accountData") or []:
        if a.get("account") == wallet:
            sol += (a.get("nativeBalanceChange") or 0) / LAMPORTS
        for tb in a.get("tokenBalanceChanges") or []:
            if tb.get("userAccount") != wallet:
                continue
            raw = tb.get("rawTokenAmount") or {}
            try:
                deltas[tb["mint"]] += int(raw.get("tokenAmount") or 0) / 10 ** int(raw.get("decimals") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            tacct[tb["mint"]] = tb.get("tokenAccount")
    sol += deltas.pop(WSOL, 0.0)  # wrapped SOL is SOL
    stable = sum(deltas.pop(m, 0.0) for m in list(deltas) if m in STABLES)
    tokens = {m: d for m, d in deltas.items() if abs(d) > 1e-12}
    if not tokens:
        return []
    fee = (t.get("fee") or 0) / LAMPORTS if t.get("feePayer") == wallet else 0.0
    tip = sum((x.get("amount") or 0) for x in t.get("nativeTransfers") or []
              if x.get("fromUserAccount") == wallet and x.get("toUserAccount") in JITO) / LAMPORTS
    out = []
    if len(tokens) > 1:  # token -> token swap: not supported in phase 1, kept visible
        return [{"sig": t.get("signature"), "ts": t.get("timestamp"), "mint": m, "side": "token_swap", "tokens": abs(d), "sol": 0.0,
                 "quote": None, "quote_amount": None, "price_sol": None, "fee_sol": fee, "tip_sol": tip, "source": t.get("source"),
                 "peer": None, "tacct": tacct.get(m)} for m, d in tokens.items()]
    mint, amt = next(iter(tokens.items()))
    traded_sol = sol + fee + tip  # what moved besides the fees: tells a SOL trade from a USDC one
    use_usd = abs(stable) >= 0.01 and abs(traded_sol) < 0.0005
    quote, qamt = ("USD", stable) if use_usd else ("SOL", sol)
    moved = abs(traded_sol) >= 0.0005 or abs(stable) >= 0.05
    if not moved:
        side = "xfer_in" if amt > 0 else "xfer_out"
        peer = None
        for x in t.get("tokenTransfers") or []:
            if x.get("mint") == mint:
                peer = x.get("fromUserAccount") if amt > 0 else x.get("toUserAccount")
        return [{"sig": t.get("signature"), "ts": t.get("timestamp"), "mint": mint, "side": side, "tokens": abs(amt), "sol": 0.0,
                 "quote": None, "quote_amount": None, "price_sol": None, "fee_sol": fee, "tip_sol": tip, "source": t.get("source"),
                 "peer": peer, "tacct": tacct.get(mint)}]
    if amt > 0 and qamt < 0:
        side = "buy"
    elif amt < 0 and qamt > 0:
        side = "sell"
    else:  # tokens and quote moved the same way: not a swap we understand
        return []
    s_amt = abs(sol) if quote == "SOL" else None
    out.append({"sig": t.get("signature"), "ts": t.get("timestamp"), "mint": mint, "side": side, "tokens": abs(amt),
                "sol": s_amt, "quote": quote, "quote_amount": abs(qamt), "price_sol": (s_amt / abs(amt)) if s_amt else None,
                "fee_sol": fee, "tip_sol": tip, "source": t.get("source"), "peer": None, "tacct": tacct.get(mint)})
    return out


# ---------------------------------------------------------------- grouping into trades (pure)
def trade_id(mint: str, first_sig: str) -> str:
    return hashlib.sha1(f"{mint}:{first_sig}".encode()).hexdigest()[:16]


def group_trades(swaps: list[dict], own: set, dust_pct: float = 1.0, sol_usd=None) -> tuple[list[dict], list[dict]]:
    """swaps (all wallets, any order) -> (trades, orphan sells). `sol` on USD-quoted swaps must already be converted.
    sol_usd(ts) -> SOL price at that time (optional; for USD PnL)."""
    by = defaultdict(list)
    for s in swaps:
        by[s["mint"]].append(s)
    trades, orphans = [], []
    for mint, ss in by.items():
        ss.sort(key=lambda s: (s.get("ts") or 0, s["sig"]))
        tr = None
        qty = cost = 0.0

        def close(t, ts):
            t["status"], t["closed_ts"] = "closed", ts
            trades.append(t)

        for s in ss:
            side, tok = s["side"], s.get("tokens") or 0
            s = dict(s)
            s["pnl_sol"] = None
            if side in ("xfer_in", "xfer_out") and s.get("peer") in own:
                continue  # between your own wallets
            if side == "token_swap":
                continue
            if side in ("buy", "xfer_in"):
                if tr is None:
                    tr = {"id": trade_id(mint, s["sig"]), "mint": mint, "first_ts": s["ts"], "first_sig": s["sig"], "wallets": set(),
                          "buys": 0, "sells": 0, "invested_sol": 0.0, "returned_sol": 0.0, "realized_sol": 0.0, "realized_usd": 0.0,
                          "fees_sol": 0.0, "peak_tokens": 0.0, "received_free": 0.0, "sent_out_cost": 0.0, "swaps": [],
                          "entry_price_sol": None, "exit_price_sol": None, "first_buy_sig": None, "last_sell_sig": None}
                    qty = cost = 0.0
                qty += tok
                if side == "buy":
                    cost += s["sol"] or 0
                    tr["invested_sol"] += s["sol"] or 0
                    tr["buys"] += 1
                    if tr["entry_price_sol"] is None:
                        tr["entry_price_sol"], tr["first_buy_sig"], tr["first_buy_ts"] = s.get("price_sol"), s["sig"], s["ts"]
                else:
                    tr["received_free"] += tok
                tr["peak_tokens"] = max(tr["peak_tokens"], qty)
            elif side == "sell":
                if tr is None or qty <= 1e-12:
                    orphans.append({**s, "reason": "sold with no position (bought before the loaded history)"})
                    continue
                sold = min(tok, qty)
                avg = cost / qty
                basis = avg * sold
                proceeds = (s["sol"] or 0) * (sold / tok if tok else 1)
                pnl = proceeds - basis
                tr["returned_sol"] += proceeds
                tr["realized_sol"] += pnl
                s["pnl_sol"] = pnl
                if sol_usd:
                    tr["realized_usd"] += pnl * (sol_usd(s["ts"]) or 0)
                tr["sells"] += 1
                tr["exit_price_sol"], tr["last_sell_sig"], tr["last_sell_ts"] = s.get("price_sol"), s["sig"], s["ts"]
                qty -= sold
                cost -= basis
                if tok > sold * 1.0001:
                    orphans.append({**s, "tokens": tok - sold, "sol": (s["sol"] or 0) - proceeds, "reason": "sold more than the tracked position"})
            elif side == "xfer_out":
                if tr is None or qty <= 1e-12:
                    continue
                gone = min(tok, qty)
                tr["sent_out_cost"] += cost / qty * gone
                cost -= cost / qty * gone
                qty -= gone
            if tr is None:
                continue
            tr["wallets"].add(s["wallet"])
            tr["fees_sol"] += (s.get("fee_sol") or 0) + (s.get("tip_sol") or 0)
            tr["swaps"].append({k: s.get(k) for k in ("wallet", "sig", "ts", "side", "tokens", "sol", "price_sol", "source", "fee_sol", "tip_sol", "quote", "pnl_sol")})
            tr["last_ts"] = s["ts"]
            if tr["peak_tokens"] and qty <= tr["peak_tokens"] * dust_pct / 100:
                tr["dust_tokens"] = max(0.0, qty)
                close(tr, s["ts"])
                tr, qty, cost = None, 0.0, 0.0
        if tr is not None:  # still open
            tr["status"], tr["closed_ts"] = "open", None
            tr["open_tokens"], tr["cost_left_sol"] = qty, cost
            trades.append(tr)
    now = time.time()
    for t in trades:
        t["wallets"] = sorted(t["wallets"])
        t["roi_pct"] = round(t["realized_sol"] / t["invested_sol"] * 100, 2) if t["invested_sol"] else None
        t["hold_s"] = int((t.get("closed_ts") or now) - t["first_ts"])
        for k in ("invested_sol", "returned_sol", "realized_sol", "realized_usd", "fees_sol", "sent_out_cost"):
            t[k] = round(t[k], 9)
        t["win"] = t["status"] == "closed" and t["realized_sol"] > 0
    trades.sort(key=lambda t: -t["first_ts"])
    return trades, orphans


# ---------------------------------------------------------------- sync (Helius)
def _store(wallet: str, rows: list[dict]) -> int:
    db = get_db()
    n = 0
    with db._lock:
        for s in rows:
            cur = db.conn.execute("""INSERT OR IGNORE INTO j_swaps(wallet,sig,ts,mint,side,tokens,sol,quote,quote_amount,price_sol,fee_sol,tip_sol,
                                     source,peer,tacct) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                  (wallet, s["sig"], s["ts"], s["mint"], s["side"], s["tokens"], s["sol"], s["quote"], s["quote_amount"],
                                   s["price_sol"], s["fee_sol"], s["tip_sol"], s["source"], s["peer"], s["tacct"]))
            n += cur.rowcount
        db.conn.commit()
    return n


def helius_page(address: str, before: str | None) -> tuple[list[dict], str | None, bool]:
    """One page of the wallet's history (newest first). Returns (txs, next_before, exhausted). Only an EMPTY page means the
    start of the history: Helius often returns fewer than 100 mid-history (it drops failed / unparsable txs)."""
    from core.kol_research import _helius_page
    txs, nxt, _short = _helius_page(address, before)
    if txs:
        return txs, txs[-1].get("signature"), False
    return [], nxt, nxt is None  # empty: either "continue from <sig>" (a stretch with nothing to parse) or the very end


def sync_wallet(address: str, page=None) -> dict:
    """Every transaction the wallet ever made, in three parts:
    NEW      newest pages until we reach a transaction we already have
    GAP      if that took more than `forward_pages` (app was off, busy wallet), the rest is fetched on the next runs
    HISTORY  older and older pages each run until the wallet's very first transaction (`backfill_done`)
    Progress is saved after every page, so an error never loses work; the error is shown on the wallet in the tab."""
    ensure_tables()
    db, c = get_db(), conf()
    if get_config().demo and page is None:  # demo trades are generated once per wallet (stable numbers)
        have = db.q("SELECT COUNT(*) n FROM j_swaps WHERE wallet=?", (address,))[0]["n"]
        n = 0 if have else _store(address, demo_swaps(address))
        db.x("UPDATE j_wallets SET synced_ts=?, backfill_done=1, swaps=(SELECT COUNT(*) FROM j_swaps WHERE wallet=?) WHERE address=?",
             (int(time.time()), address, address))
        return {"added": n}
    if page is None:
        if not env("HELIUS_API_KEY"):
            raise RuntimeError("needs a Helius API key (⚙ SETTINGS): it reads your wallet's public transaction history")
        page = helius_page
    w = dict(db.q("SELECT * FROM j_wallets WHERE address=?", (address,))[0])
    known = {r["sig"] for r in db.q("SELECT sig FROM j_swaps WHERE wallet=?", (address,))}
    added, pages = 0, 0

    def take(txs):
        nonlocal added, pages
        pages += 1
        rows = [s for t in txs for s in parse_tx(t, address)]
        added += _store(address, rows)
        ts = [t.get("timestamp") for t in txs if t.get("timestamp")]
        if ts:
            db.x("UPDATE j_wallets SET oldest_ts=MIN(IFNULL(oldest_ts, ?), ?), pages=IFNULL(pages,0)+1 WHERE address=?", (min(ts), min(ts), address))
        return any(t.get("signature") in known for t in txs)

    # NEW: newest first, until we touch history we already have
    before, first_run = None, not known and not w.get("oldest_sig")
    for i in range(c["forward_pages"]):
        txs, nxt, done = page(address, before)
        hit = take(txs)
        if first_run and i == 0 and txs:
            db.x("UPDATE j_wallets SET oldest_sig=IFNULL(oldest_sig, ?) WHERE address=?", (nxt, address))
        if hit or done:
            if done and first_run:  # the whole history fit in the first pass
                db.x("UPDATE j_wallets SET backfill_done=1 WHERE address=?", (address,))
            break
        before = nxt
        if first_run:
            db.x("UPDATE j_wallets SET oldest_sig=? WHERE address=?", (before, address))
    else:
        if not first_run:  # didn't reach known history yet: remember where to continue (newest gap first)
            db.x("UPDATE j_wallets SET gap_sig=? WHERE address=?", (before, address))

    # GAP: continue a NEW pass that ran out of pages last time
    gap = db.q("SELECT gap_sig FROM j_wallets WHERE address=?", (address,))[0]["gap_sig"]
    n = 0
    while gap and n < c["backfill_pages_per_run"]:
        txs, nxt, done = page(address, gap)
        n += 1
        if take(txs) or done:
            gap = None
        else:
            gap = nxt
        db.x("UPDATE j_wallets SET gap_sig=? WHERE address=?", (gap, address))

    # HISTORY: older pages until the very first transaction
    w = dict(db.q("SELECT * FROM j_wallets WHERE address=?", (address,))[0])
    if not w["backfill_done"]:
        before = w["oldest_sig"] or (db.q("SELECT sig FROM j_swaps WHERE wallet=? ORDER BY ts ASC LIMIT 1", (address,)) or [{"sig": None}])[0]["sig"]
        for _ in range(c["backfill_pages_per_run"]):
            txs, nxt, done = page(address, before)
            take(txs)
            if done:
                db.x("UPDATE j_wallets SET backfill_done=1 WHERE address=?", (address,))
                break
            before = nxt
            db.x("UPDATE j_wallets SET oldest_sig=? WHERE address=?", (before, address))
    db.x("UPDATE j_wallets SET synced_ts=?, last_error=NULL, swaps=(SELECT COUNT(*) FROM j_swaps WHERE wallet=?) WHERE address=?",
         (int(time.time()), address, address))
    return {"added": added, "pages": pages}


# ---------------------------------------------------------------- SOL price history
_SOLP: dict[int, float] = {}


def sol_usd_at(ts: int | None) -> float | None:
    """SOL/USD at that hour (GeckoTerminal SOL/USDC candles, cached in kv). Falls back to the latest known price."""
    if not ts:
        return None
    hour = int(ts) // 3600 * 3600
    if hour in _SOLP:
        return _SOLP[hour]
    db = get_db()
    v = db.kv_get(f"solusd:{hour}")
    if v:
        _SOLP[hour] = v
        return v
    if get_config().demo:
        import math
        v = round(150 + 25 * math.sin(hour / 86400 / 3), 2)
        _SOLP[hour] = v
        return v
    try:  # one call returns up to 1000 hours ending at this hour
        from core import http
        base = get_config().get_path("sources.geckoterminal.base_url", "https://api.geckoterminal.com/api/v2")
        r = http.get(f"{base}/networks/solana/pools/{SOL_USDC_POOL}/ohlcv/hour?limit=1000&before_timestamp={hour + 3600}",
                     rate_key="geckoterminal", per_min=24, retries=1)
        rows = ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
        with db._lock:
            for t0, o, h, lo, cl, vol in rows:
                h0 = int(t0) // 3600 * 3600
                _SOLP[h0] = float(cl)
                db.conn.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (f"solusd:{h0}", json.dumps(float(cl))))
            db.conn.commit()
    except Exception:
        pass
    return _SOLP.get(hour) or float(db.kv_get("sol_usd") or 0) or None


# ---------------------------------------------------------------- rebuild + enrichment
def rebuild() -> dict:
    """Recompute every trade from the stored swaps (all your wallets together). Journal data attaches by trade id."""
    ensure_tables()
    db = get_db()
    own = {w["address"] for w in wallets()}
    rows = [dict(r) for r in db.q("SELECT * FROM j_swaps")]
    for r in rows:  # USD-quoted swaps -> SOL at that hour
        if r["sol"] is None and r["quote"] == "USD" and r["quote_amount"]:
            p = sol_usd_at(r["ts"])
            fees = (r["fee_sol"] or 0) + (r["tip_sol"] or 0)
            r["sol"] = (r["quote_amount"] / p if p else 0.0) + (fees if r["side"] == "buy" else -fees)  # still net of SOL fees
            r["price_sol"] = r["sol"] / r["tokens"] if r["tokens"] else None
    trades, orphans = group_trades(rows, own, conf()["dust_pct"], sol_usd_at)
    with db._lock:
        db.conn.execute("DELETE FROM j_trades")
        db.conn.execute("DELETE FROM j_orphans")
        for t in trades:
            db.conn.execute("INSERT INTO j_trades(id,mint,status,first_ts,last_ts,data) VALUES(?,?,?,?,?,?)",
                            (t["id"], t["mint"], t["status"], t["first_ts"], t.get("last_ts"), json.dumps(t, default=str)))
        for o in orphans:
            db.conn.execute("INSERT OR IGNORE INTO j_orphans(wallet,sig,mint,ts,sol,tokens) VALUES(?,?,?,?,?,?)",
                            (o["wallet"], o["sig"], o["mint"], o["ts"], o.get("sol"), o.get("tokens")))
        db.conn.commit()
    return {"trades": len(trades), "orphans": len(orphans)}


def _supply(mint: str) -> float | None:
    try:
        from core.kol_research import token_info
        info, _ = token_info([mint], {mint})
        return (info.get(mint) or {}).get("supply")
    except Exception:
        return None


def _token_candles(mint: str, t0: int, t1: int) -> list:
    """Price candles (USD) covering the hold: the coin's top pool on GeckoTerminal, minute/15m/hour by hold length."""
    from core import http
    base = get_config().get_path("sources.geckoterminal.base_url", "https://api.geckoterminal.com/api/v2")
    pools = http.get(f"{base}/networks/solana/tokens/{mint}/pools?page=1", rate_key="geckoterminal", per_min=24, retries=1)
    plist = (pools or {}).get("data") or []
    if not plist:
        return []
    pool = plist[0]["attributes"]["address"]
    span = max(60, t1 - t0)
    tf, agg = ("minute", 1) if span <= 16 * 3600 else ("minute", 15) if span <= 10 * 86400 else ("hour", 1)
    r = http.get(f"{base}/networks/solana/pools/{pool}/ohlcv/{tf}?aggregate={agg}&limit=1000&before_timestamp={t1 + 60}&currency=usd&token=base",
                 rate_key="geckoterminal", per_min=24, retries=1)
    rows = ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
    return [x for x in rows if t0 - 60 <= x[0] <= t1 + 60]


def _balance_before(wallet: str, sig: str) -> float | None:
    """The wallet's exact SOL balance just before that transaction (pre-balance from the RPC)."""
    from core import rpc
    try:
        r = rpc.call("getTransaction", [sig, {"maxSupportedTransactionVersion": 0, "encoding": "json"}])
        tx = (r or {}).get("result") or {}
        keys = [k if isinstance(k, str) else k.get("pubkey") for k in ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []]
        if wallet in keys:
            return (tx.get("meta") or {}).get("preBalances", [])[keys.index(wallet)] / LAMPORTS
    except Exception:
        pass
    return None


ENRICH_VERSION = 2  # bump when enrich() adds fields: every trade is re-enriched once


def enrich(trade: dict) -> dict:
    """Market numbers for one trade. Never invented: a value we can't get stays None (shown as unknown)."""
    out = {"ts": int(time.time()), "v": ENRICH_VERSION}
    demo = get_config().demo
    sup = 1e9 if demo else _supply(trade["mint"])
    p_entry, p_exit = sol_usd_at(trade.get("first_buy_ts") or trade["first_ts"]), sol_usd_at(trade.get("last_sell_ts"))
    if trade.get("entry_price_sol") and p_entry and sup:
        out["entry_mcap"] = round(trade["entry_price_sol"] * p_entry * sup)
    if trade.get("exit_price_sol") and p_exit and sup:
        out["exit_mcap"] = round(trade["exit_price_sol"] * p_exit * sup)
    out["sol_usd_entry"], out["sol_usd_exit"], out["supply"] = p_entry, p_exit, sup
    t1 = trade.get("closed_ts") or int(time.time())
    if demo:
        import random
        r = random.Random(trade["id"])
        if out.get("entry_mcap"):
            out["max_mcap_hold"] = round(max(out["entry_mcap"], out.get("exit_mcap") or 0) * r.uniform(1.0, 2.6))
            out["min_mcap_hold"] = round(min(out["entry_mcap"], out.get("exit_mcap") or out["entry_mcap"]) * r.uniform(0.45, 1.0))
        if out.get("exit_mcap") and trade.get("closed_ts"):
            out["max_mcap_after_24h"] = round(out["exit_mcap"] * r.choice([r.uniform(0.2, 1.1), r.uniform(0.2, 1.1), r.uniform(1.2, 6.0)]))
            out["after_done"] = 1
        out["balance_before_sol"] = round(r.uniform(8, 40), 3)
    else:
        try:
            now = int(time.time())
            closed = trade.get("closed_ts")
            t_end = min(now, closed + 86400) if closed else t1
            c = _token_candles(trade["mint"], trade["first_ts"], t_end)
            hold = [x for x in c if x[0] <= t1]
            after = [x for x in c if closed and x[0] > closed]
            if hold and sup:
                out["max_mcap_hold"] = round(max(x[2] for x in hold) * sup)
                out["min_mcap_hold"] = round(min(x[3] for x in hold) * sup)
                out["candles"] = len(c)
            if after and sup:  # what it did in the 24h after you sold (complete once 24h have passed)
                out["max_mcap_after_24h"] = round(max(x[2] for x in after) * sup)
                out["after_done"] = 1 if now >= closed + 86400 else 0
        except Exception as e:
            out["candles_error"] = str(e)[:100]
        if trade.get("first_buy_sig") and trade["wallets"]:
            out["balance_before_sol"] = _balance_before(trade["wallets"][0], trade["first_buy_sig"])
    if out.get("balance_before_sol") and trade.get("invested_sol"):
        first = next((s for s in trade["swaps"] if s["side"] == "buy"), None)
        if first and first.get("sol"):
            out["size_pct_wallet"] = round(first["sol"] / out["balance_before_sol"] * 100, 2)
    if out.get("max_mcap_hold") and out.get("exit_mcap"):
        out["left_on_table_x"] = round(out["max_mcap_hold"] / out["exit_mcap"], 2)  # how much higher it went than where you sold
    if out.get("max_mcap_hold") and out.get("entry_mcap"):
        out["max_x_from_entry"] = round(out["max_mcap_hold"] / out["entry_mcap"], 2)
    if out.get("min_mcap_hold") and out.get("entry_mcap"):
        out["max_drawdown_pct"] = round((1 - out["min_mcap_hold"] / out["entry_mcap"]) * 100, 1)  # worst point vs your entry
    if out.get("max_mcap_after_24h") and out.get("exit_mcap"):
        out["after_exit_x"] = round(out["max_mcap_after_24h"] / out["exit_mcap"], 2)  # peak in the 24h after you sold / your exit
    return out


def enrich_due(limit: int | None = None) -> int:
    ensure_tables()
    db = get_db()
    limit = limit or conf()["enrich_per_run"]
    now = int(time.time())
    rows = db.q("""SELECT t.id, t.data FROM j_trades t LEFT JOIN j_enrich e ON e.trade_id = t.id
                   WHERE e.trade_id IS NULL OR (t.status='open' AND e.ts < ?)
                      OR IFNULL(json_extract(e.data,'$.v'), 0) < ?
                      OR (t.status='closed' AND IFNULL(json_extract(e.data,'$.after_done'), 0) = 0 AND e.ts < ? AND t.last_ts > ?)
                   ORDER BY t.first_ts DESC LIMIT ?""",
                (now - 1800, ENRICH_VERSION, now - 3600, now - 3 * 86400, limit))
    n = 0
    for r in rows:
        t = json.loads(r["data"])
        try:
            e = enrich(t)
        except Exception as ex:
            e = {"ts": int(time.time()), "error": str(ex)[:120]}
        db.x("INSERT OR REPLACE INTO j_enrich(trade_id,ts,data) VALUES(?,?,?)", (r["id"], e["ts"], json.dumps(e)))
        n += 1
    return n


# ---------------------------------------------------------------- read API
def _info(mints: list[str]) -> dict:
    out = {}
    db = get_db()
    for m in mints:
        c = db.get_coin(m)
        if c:
            out[m] = {"symbol": c.get("symbol"), "name": c.get("name"), "image": c.get("image")}
    missing = [m for m in mints if m not in out]
    if missing and not get_config().demo:
        try:
            from core.kol_research import token_info
            info, _ = token_info(missing)
            for m in missing:
                i = info.get(m) or {}
                out[m] = {"symbol": i.get("symbol"), "name": i.get("name"), "image": i.get("image")}
        except Exception:
            pass
    return out


def trades(status: str = "all", q: str = "", limit: int = 500) -> list[dict]:
    ensure_tables()
    db = get_db()
    where, args = [], []
    if status in ("open", "closed"):
        where.append("t.status=?")
        args.append(status)
    rows = db.q(f"""SELECT t.data, e.data AS e FROM j_trades t LEFT JOIN j_enrich e ON e.trade_id=t.id
                   {('WHERE ' + ' AND '.join(where)) if where else ''} ORDER BY t.first_ts DESC LIMIT ?""", (*args, limit))
    out = [{**json.loads(r["data"]), "market": json.loads(r["e"]) if r["e"] else None} for r in rows]
    info = _info(list({t["mint"] for t in out}))
    for t in out:
        t.update(info.get(t["mint"]) or {})
    if status == "wins":
        out = [t for t in out if t["win"]]
    elif status == "losses":
        out = [t for t in out if t["status"] == "closed" and not t["win"]]
    if q:
        ql = q.lower()
        out = [t for t in out if ql in (t.get("symbol") or "").lower() or ql in (t.get("name") or "").lower() or ql in t["mint"].lower()]
    return out


def trade(tid: str) -> dict | None:
    r = [t for t in trades(limit=100000) if t["id"] == tid]
    return r[0] if r else None


def summary() -> dict:
    ensure_current()
    ts = trades(limit=100000)
    closed = [t for t in ts if t["status"] == "closed"]
    wins = [t for t in closed if t["win"]]
    losses = [t for t in closed if not t["win"]]
    curve, run = [], 0.0
    for t in sorted(closed, key=lambda t: t["closed_ts"]):
        run += t["realized_sol"]
        curve.append([t["closed_ts"], round(run, 4)])
    avg_w = sum(t["realized_sol"] for t in wins) / len(wins) if wins else None
    avg_l = sum(t["realized_sol"] for t in losses) / len(losses) if losses else None
    wr = len(wins) / len(closed) if closed else None
    orph = get_db().q("SELECT COUNT(*) n, SUM(sol) s FROM j_orphans")[0]
    return {"trades": len(ts), "open": len(ts) - len(closed), "closed": len(closed), "wins": len(wins),
            "win_rate": round(wr * 100, 1) if wr is not None else None,
            "realized_sol": round(sum(t["realized_sol"] for t in closed), 4),
            "realized_usd": round(sum(t["realized_usd"] for t in closed), 2),
            "avg_win_sol": round(avg_w, 4) if avg_w is not None else None, "avg_loss_sol": round(avg_l, 4) if avg_l is not None else None,
            "expectancy_sol": round(sum(t["realized_sol"] for t in closed) / len(closed), 4) if closed else None,
            "fees_sol": round(sum(t["fees_sol"] for t in ts), 4), "curve": curve,
            "orphans": {"count": orph["n"], "sol": round(orph["s"] or 0, 4)}, "wallets": wallets()}


PERIODS = {"1d": (86400, 3600), "7d": (7 * 86400, 6 * 3600), "30d": (30 * 86400, 86400)}  # window, bar size


TRADES_VERSION = 2  # bump when group_trades() output changes: stored trades are rebuilt once


def ensure_current():
    db = get_db()
    ensure_tables()
    if db.kv_get("journal_trades_version") != TRADES_VERSION:
        rebuild()
        db.kv_set("journal_trades_version", TRADES_VERSION)


def pnl_chart(period: str = "7d", now: int | None = None, trade_list: list[dict] | None = None) -> dict:
    """Realized PnL inside the window, counted when each SELL happened (a partial sell counts on its own day), as bars per
    hour (1D) / 6h (7D) / day (30D) plus the running total. Open bags aren't counted: nothing is guessed."""
    win, step = PERIODS.get(period, PERIODS["7d"])
    now = int(now or time.time())
    start = now - win
    if trade_list is None:
        ensure_current()
    ts = trade_list if trade_list is not None else trades(limit=100000)
    sells = sorted(((s["ts"], s["pnl_sol"], t) for t in ts for s in t["swaps"] if s.get("pnl_sol") is not None and s["ts"] >= start),
                   key=lambda x: x[0])
    first = start // step * step
    bars = {b: 0.0 for b in range(first, now + 1, step)}
    for t0, p, _ in sells:
        bars[t0 // step * step] = bars.get(t0 // step * step, 0.0) + p
    series, run = [], 0.0
    for b in sorted(bars):
        run += bars[b]
        series.append({"ts": b, "pnl": round(bars[b], 4), "cum": round(run, 4)})
    closed = [t for t in ts if t["status"] == "closed" and (t.get("closed_ts") or 0) >= start]
    wins = [t for t in closed if t["win"]]
    best = max(closed, key=lambda t: t["realized_sol"], default=None)
    worst = min(closed, key=lambda t: t["realized_sol"], default=None)
    pick = lambda t: {"id": t["id"], "symbol": t.get("symbol"), "mint": t["mint"], "realized_sol": t["realized_sol"]} if t else None
    usd = sum(p * (sol_usd_at(t0) or 0) for t0, p, _ in sells)
    return {"period": period, "step_s": step, "series": series, "realized_sol": round(run, 4), "realized_usd": round(usd, 2),
            "sells": len(sells), "closed": len(closed), "wins": len(wins),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None, "best": pick(best), "worst": pick(worst)}


# ---------------------------------------------------------------- worker
_started = [False]
_busy = threading.Lock()


def run_once() -> dict:
    with _busy:
        res = {}
        for w in wallets():
            try:
                res[w["address"]] = sync_wallet(w["address"])
            except Exception as e:
                res[w["address"]] = {"error": str(e)[:160]}
                get_db().x("UPDATE j_wallets SET last_error=?, error_ts=? WHERE address=?", (str(e)[:200], int(time.time()), w["address"]))
                log("KOLS", f"journal sync {w['address'][:6]}: {e}", "warn")
        res["rebuild"] = rebuild()
        res["enriched"] = enrich_due()
        try:
            from core import journal_review
            res["reviewed"] = journal_review.review_due()
        except Exception as e:
            log("KOLS", f"journal review: {e}", "warn")
        return res


def start_worker():
    if _started[0]:
        return
    _started[0] = True

    def loop():
        time.sleep(25)
        while True:
            try:
                if wallets():
                    run_once()
            except Exception as e:
                log("KOLS", f"journal: {e}", "warn")
            time.sleep(conf()["sync_every_s"])
    threading.Thread(target=loop, daemon=True, name="journal").start()


# ---------------------------------------------------------------- demo data (so the tab can be tried without a wallet)
def demo_swaps(wallet: str) -> list[dict]:
    import random
    r = random.Random(wallet)
    db = get_db()
    coins = db.coins("is_runner=1", (), order="ath_mcap DESC", limit=40)
    now = int(time.time())
    out = []
    for i, c in enumerate(coins[:24]):
        t0 = now - r.randint(1, 20) * 86400 - r.randint(0, 80000)
        p = r.uniform(2e-8, 2e-7)
        size = round(r.choice([0.25, 0.5, 1, 1.5, 2, 3]), 2)
        tok = size / p
        out.append({"sig": f"demo{i}b1{wallet[:4]}", "ts": t0, "mint": c["mint"], "side": "buy", "tokens": tok, "sol": size, "quote": "SOL",
                    "quote_amount": size, "price_sol": p, "fee_sol": 0.000105, "tip_sol": 0.001, "source": r.choice(["PUMP_FUN", "PUMP_AMM", "JUPITER"]),
                    "peer": None, "tacct": None})
        held = tok
        if r.random() < 0.3:  # added to the position
            p2 = p * r.uniform(0.7, 1.6)
            add = r.choice([0.25, 0.5, 1])
            out.append({"sig": f"demo{i}b2{wallet[:4]}", "ts": t0 + r.randint(60, 1200), "mint": c["mint"], "side": "buy", "tokens": add / p2,
                        "sol": add, "quote": "SOL", "quote_amount": add, "price_sol": p2, "fee_sol": 0.000105, "tip_sol": 0.001,
                        "source": "JUPITER", "peer": None, "tacct": None})
            held += add / p2
        if i < 21:  # most closed, some partially first
            exits = [0.5, 1.0] if r.random() < 0.4 else [1.0]
            ts = t0 + r.randint(120, 3600)
            left = held
            for k, frac in enumerate(exits):
                ts += r.randint(60, 7200)
                px = p * r.choice([r.uniform(0.15, 0.9), r.uniform(1.1, 4.5)])
                sell = left * (0.5 if frac < 1 else 1.0)
                left -= sell
                out.append({"sig": f"demo{i}s{k}{wallet[:4]}", "ts": ts, "mint": c["mint"], "side": "sell", "tokens": sell, "sol": sell * px * 0.99,
                            "quote": "SOL", "quote_amount": sell * px * 0.99, "price_sol": px * 0.99, "fee_sol": 0.000105, "tip_sol": 0.001,
                            "source": "PUMP_AMM", "peer": None, "tacct": None})
    return out

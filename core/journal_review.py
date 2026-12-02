"""TRENCH JOURNAL · reviews: what you did right and wrong on each trade, and the patterns across all of them.

Rules (from the brief): every number is computed HERE, in code, from your real swaps + market data. Claude (only with an
ANTHROPIC_API_KEY) may rewrite the critique in plain words, but it is given only these numbers, must cite the trade id, and its
text is thrown away if it contains a number that isn't in the data it was given. Without a key you get the rule-based review.

facts(t)      every measured number for one trade (None = unknown, never guessed)
notes(f)      rule-based critique: mistakes / good moves, each with the numbers it rests on
patterns()    across closed trades: buckets (entry mcap, size, hold time, adds, hour, narrative, REAL/fake) whose win rate or
              PnL differs from your overall record, each with the ids of the trades that prove it
mistakes()    totals per mistake type: how many trades, how much SOL they cost, which trades"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import defaultdict

from core.db import get_db
from core.events import log

MIN_N = 3          # a pattern needs at least this many trades in its bucket
MIN_GAP_PTS = 15   # ... and a win rate this far from your overall one (or PnL of the opposite sign)

MISTAKES = {
    "gave_back": "Gave back a winner",
    "sold_early": "Sold early",
    "bought_top": "Bought the top",
    "averaged_down": "Averaged down into a loser",
    "no_stop": "No stop: rode it down",
    "oversized": "Oversized",
    "fee_drag": "Fees ate the trade",
    "bought_fake": "Bought a fake",
}
GOOD = {"good_exit": "Sold near the high", "cut_fast": "Cut the loss fast", "let_it_run": "Let it run"}


def _r(x, d=1):
    return None if x is None else round(x, d)


# ---------------------------------------------------------------- one trade
def coin_check(mint: str) -> dict:
    """What Trench Scope knows about the coin: the scanner's verdict if it tracked it, else the journal's own check."""
    c = get_db().get_coin(mint) or {}
    if c.get("is_real") is not None:
        return c
    r = get_db().q("SELECT data FROM j_checks WHERE mint=?", (mint,))
    return {**c, **json.loads(r[0]["data"])} if r else c


def facts(t: dict) -> dict:
    m = t.get("market") or {}
    coin = coin_check(t["mint"])
    buys = [s for s in t.get("swaps") or [] if s["side"] == "buy"]
    sells = [s for s in t.get("swaps") or [] if s["side"] == "sell"]
    p1 = buys[0].get("price_sol") if buys else None
    later = [s.get("price_sol") for s in buys[1:] if s.get("price_sol")]
    first_sell = min((s["ts"] for s in sells), default=None)
    entry, exit_, top = m.get("entry_mcap"), m.get("exit_mcap"), m.get("max_mcap_hold")
    return {
        "trade_id": t["id"], "symbol": t.get("symbol"), "status": t["status"], "win": t.get("win"),
        "invested_sol": _r(t.get("invested_sol"), 3), "realized_sol": _r(t.get("realized_sol"), 3), "roi_pct": _r(t.get("roi_pct")),
        "hold_min": _r((t.get("hold_s") or 0) / 60), "buys": t.get("buys"), "sells": t.get("sells"),
        "first_sell_after_min": _r((first_sell - t["first_ts"]) / 60) if first_sell else None,
        "entry_mcap": entry, "exit_mcap": exit_, "max_mcap_hold": top, "min_mcap_hold": m.get("min_mcap_hold"),
        "max_x_from_entry": m.get("max_x_from_entry"), "max_drawdown_pct": m.get("max_drawdown_pct"),
        "peak_capture_pct": _r(exit_ / top * 100) if exit_ and top else None,          # your exit as % of the high while you held
        "max_mcap_after_24h": m.get("max_mcap_after_24h"), "after_exit_x": m.get("after_exit_x"),
        "size_pct_wallet": m.get("size_pct_wallet"),
        "fees_pct": _r((t.get("fees_sol") or 0) / t["invested_sol"] * 100) if t.get("invested_sol") else None,
        "added_lower": bool(p1 and any(p < p1 * 0.97 for p in later)), "added_higher": bool(p1 and any(p > p1 * 1.03 for p in later)),
        "coin_real": coin.get("is_real"), "coin_fake": ((coin.get("fake") or {}).get("headline")) if coin.get("is_real") is False else None,
        "themes": coin.get("themes") or [], "hour": time.localtime(t["first_ts"]).tm_hour,
    }


def _usd(v):
    if v is None:
        return "?"
    return f"${v / 1e6:.2f}M" if v >= 1e6 else f"${v / 1e3:.1f}k" if v >= 1e3 else f"${v:.0f}"


def notes(f: dict) -> list[dict]:
    """Rule-based critique. Each note: key, tone (mistake / good / info), title, text, numbers it used."""
    out = []
    closed, roi = f["status"] == "closed", f["roi_pct"]

    def add(key, tone, text, **nums):
        out.append({"key": key, "tone": tone, "title": MISTAKES.get(key) or GOOD.get(key) or key, "text": text, "numbers": nums})

    if closed and f["max_x_from_entry"] and f["max_x_from_entry"] >= 1.5 and roi is not None and roi <= 0:
        add("gave_back", "mistake", f"It was up {f['max_x_from_entry']}x from your entry while you held, and you closed at {roi:+.1f}%. "
            f"A take-profit at 1.5x-2x would have locked it in.", max_x=f["max_x_from_entry"], roi=roi)
    if closed and f["after_exit_x"] and f["after_exit_x"] >= 2:
        add("sold_early", "mistake", f"In the 24h after your last sell it went to {_usd(f['max_mcap_after_24h'])}, {f['after_exit_x']}x your exit "
            f"at {_usd(f['exit_mcap'])}. Keeping a small runner bag would have caught some of that.",
            after_x=f["after_exit_x"], exit_mcap=f["exit_mcap"], after_mcap=f["max_mcap_after_24h"])
    if closed and f["max_x_from_entry"] is not None and f["max_x_from_entry"] < 1.1 and roi is not None and roi < 0:
        add("bought_top", "mistake", f"It never traded more than {max(0, (f['max_x_from_entry'] - 1) * 100):.0f}% above your entry at "
            f"{_usd(f['entry_mcap'])}: you bought at or near the top.", max_x=f["max_x_from_entry"], entry_mcap=f["entry_mcap"])
    if f["added_lower"] and roi is not None and roi < 0:
        add("averaged_down", "mistake", f"You added at a lower price than your first buy ({f['buys']} buys) and it kept falling: "
            f"the add made the loss bigger ({f['realized_sol']:+.3f} SOL).", buys=f["buys"], realized=f["realized_sol"])
    if closed and roi is not None and roi <= -50:
        add("no_stop", "mistake", f"Closed at {roi:+.1f}%. Without a stop, a -30% to -40% exit would have saved most of the "
            f"{abs(f['realized_sol']):.3f} SOL.", roi=roi, realized=f["realized_sol"])
    if f["size_pct_wallet"] and f["size_pct_wallet"] >= 20:
        add("oversized", "mistake", f"Your first buy was {f['size_pct_wallet']}% of the wallet. One rug at that size wipes out several wins.",
            size_pct=f["size_pct_wallet"])
    if f["fees_pct"] and f["fees_pct"] >= 3:
        add("fee_drag", "mistake", f"Fees and tips were {f['fees_pct']}% of what you put in ({f['buys']} buys, {f['sells']} sells): "
            f"too many small fills for this size.", fees_pct=f["fees_pct"])
    if f["coin_real"] is False:
        luck = (f" You still made {f['realized_sol']:+.3f} SOL, but that was luck: fakes usually end in a dump."
                if f["realized_sol"] and f["realized_sol"] > 0 else "")
        add("bought_fake", "mistake", f"Trench Scope flags this coin as fake: {f['coin_fake'] or 'it failed a REAL check'}.{luck}")
    if closed and roi is not None and roi > 0 and f["peak_capture_pct"] and f["peak_capture_pct"] >= 75:
        add("good_exit", "good", f"You sold at {f['peak_capture_pct']}% of the high it made while you held.", capture=f["peak_capture_pct"])
    if closed and roi is not None and -30 < roi < 0 and f["hold_min"] is not None and f["hold_min"] <= 30:
        add("cut_fast", "good", f"Small loss ({roi:+.1f}%), cut within {f['hold_min']:.0f} min. That's how losers should look.", roi=roi)
    if closed and roi is not None and roi >= 100:
        add("let_it_run", "good", f"{roi:+.1f}% on this one: you held for the move.", roi=roi)
    return out


def verdict(f: dict, ns: list[dict]) -> str:
    bad = [n for n in ns if n["tone"] == "mistake"]
    if f["status"] != "closed":
        return "open: review comes when it's closed" if not bad else "open · watch out"
    if f["win"]:
        return "clean win" if not bad else "win, but " + bad[0]["title"].lower()
    return "loss: " + bad[0]["title"].lower() if bad else "loss: fair trade, it just didn't work"


def review(t: dict, with_ai: bool = True) -> dict:
    ensure_tables()
    f = facts(t)
    ns = notes(f)
    out = {"facts": f, "notes": ns, "verdict": verdict(f, ns), "ai": None}
    if with_ai:
        r = get_db().q("SELECT ai, key FROM j_reviews WHERE trade_id=?", (t["id"],))
        if r and r[0]["key"] == _key(f, ns):
            out["ai"] = r[0]["ai"]
    return out


# ---------------------------------------------------------------- across trades
def _bucket_defs():
    def mc(f):
        v = f["entry_mcap"]
        return None if v is None else "under $10k" if v < 10e3 else "$10k-30k" if v < 30e3 else "$30k-100k" if v < 100e3 else "over $100k"

    def size(f):
        v = f["size_pct_wallet"]
        return None if v is None else "under 5% of wallet" if v < 5 else "5-15% of wallet" if v < 15 else "over 15% of wallet"

    def hold(f):
        v = f["hold_min"]
        return None if v is None else "under 5 min" if v < 5 else "5-30 min" if v < 30 else "30 min-3h" if v < 180 else "over 3h"

    def adds(f):
        return ("with one buy" if (f["buys"] or 0) <= 1 else "where you added lower" if f["added_lower"]
                else "where you added higher" if f["added_higher"] else "with 2+ buys")

    def hour(f):
        h = f["hour"]
        return "00-06h" if h < 6 else "06-12h" if h < 12 else "12-18h" if h < 18 else "18-24h"

    def real(f):
        return {True: "REAL coins", False: "coins flagged fake"}.get(f["coin_real"])

    return [("entry market cap", "entered at", mc), ("size", "sized", size), ("hold time", "held", hold), ("adds", "", adds),
            ("time of day", "opened", hour), ("coin check", "on", real)]


def _closed_facts():
    from core import journal
    ts = [t for t in journal.trades(limit=100000) if t["status"] == "closed"]
    return ts, [facts(t) for t in ts]


def _stat(fs: list[dict]) -> dict:
    n = len(fs)
    w = sum(1 for f in fs if f["win"])
    pnl = sum(f["realized_sol"] or 0 for f in fs)
    return {"n": n, "win_rate": round(w / n * 100, 1) if n else None, "pnl_sol": round(pnl, 3),
            "avg_sol": round(pnl / n, 3) if n else None}


def patterns(fs: list[dict] | None = None) -> dict:
    if fs is None:
        _, fs = _closed_facts()
    overall = _stat(fs)
    out = []
    if overall["n"] < MIN_N * 2:
        return {"overall": overall, "patterns": [], "note": f"needs at least {MIN_N * 2} closed trades ({overall['n']} so far)"}
    dims = [(n, v, fn) for n, v, fn in _bucket_defs()]
    by_theme = defaultdict(list)
    for f in fs:
        for th in f["themes"][:2]:
            by_theme[th].append(f)
    groups = []
    for name, verb, fn in dims:
        b = defaultdict(list)
        for f in fs:
            k = fn(f)
            if k:
                b[k].append(f)
        groups += [(name, verb, k, v) for k, v in b.items()]
    groups += [("narrative", "in", th, v) for th, v in by_theme.items()]
    for name, verb, k, members in groups:
        if len(members) < MIN_N or len(members) == len(fs):
            continue
        s = _stat(members)
        gap = (s["win_rate"] or 0) - (overall["win_rate"] or 0)
        flips = (s["pnl_sol"] < 0) != (overall["pnl_sol"] < 0)
        if abs(gap) < MIN_GAP_PTS and not flips:
            continue
        good = s["avg_sol"] > (overall["avg_sol"] or 0)
        what = f"{verb} {k}".strip()
        text = (f"Trades {what}: {s['n']} trades, {s['win_rate']}% won vs {overall['win_rate']}% overall, "
                f"{s['pnl_sol']:+.3f} SOL total ({s['avg_sol']:+.3f} per trade vs {overall['avg_sol']:+.3f}).")
        ids = [f["trade_id"] for f in sorted(members, key=lambda f: f["realized_sol"] or 0, reverse=good)]
        out.append({"dimension": name, "bucket": k, "tone": "good" if good else "bad", **s, "gap_pts": round(gap, 1), "text": text,
                    "trade_ids": ids, "impact": abs((s["avg_sol"] - (overall["avg_sol"] or 0)) * s["n"])})
    out.sort(key=lambda p: -p["impact"])
    return {"overall": overall, "patterns": out[:12]}


def mistakes(fs: list[dict] | None = None) -> list[dict]:
    if fs is None:
        _, fs = _closed_facts()
    agg = defaultdict(lambda: {"n": 0, "sol": 0.0, "ids": []})
    for f in fs:
        for n in notes(f):
            if n["tone"] != "mistake":
                continue
            a = agg[n["key"]]
            a["n"] += 1
            a["sol"] += f["realized_sol"] or 0
            a["ids"].append(f["trade_id"])
    return sorted([{"key": k, "title": MISTAKES[k], "trades": v["n"], "pnl_sol": round(v["sol"], 3), "trade_ids": v["ids"]}
                   for k, v in agg.items()], key=lambda x: x["pnl_sol"])


# ---------------------------------------------------------------- Claude (optional): words only, never numbers
NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")


def _allowed_numbers(obj) -> set[str]:
    out = set()

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, bool) or v is None:
            return
        elif isinstance(v, (int, float)):
            for d in (0, 1, 2, 3):
                out.add(f"{abs(v):.{d}f}")
            out.add(str(abs(v)))
            if abs(v) >= 1000:  # $12.3k / $1.2M style
                out.add(f"{abs(v) / 1e3:.1f}")
                out.add(f"{abs(v) / 1e3:.0f}")
                out.add(f"{abs(v) / 1e6:.2f}")
                out.add(f"{abs(v) / 1e6:.1f}")
        elif isinstance(v, str):
            for m in NUM.findall(v):
                out.add(m.lstrip("+-").replace(",", ""))
    walk(obj)
    return out


def grounded(text: str, data, must_cite: list[str]) -> bool:
    """True when every number in Claude's text is in the data it was given and every required trade id is cited."""
    allowed = _allowed_numbers(data) | {str(i) for i in range(0, 11)}
    for m in NUM.findall(text.replace("[trade:", "[trade: ")):
        n = m.lstrip("+-").replace(",", "")
        if n not in allowed and not ("." in n and n.rstrip("0").rstrip(".") in allowed):
            return False
    return all(f"[trade:{i}]" in text or f"trade:{i}" in text for i in must_cite)


def _key(f, ns) -> str:
    return hashlib.sha1(json.dumps([f, ns], sort_keys=True, default=str).encode()).hexdigest()[:16]


SYS = ("You are a blunt, practical memecoin trading coach reviewing ONE of the user's own trades. You get JSON with numbers "
       "computed by code and rule-based notes. Write 2-3 short sentences: what they did, what to do differently next time. "
       "Use ONLY numbers that appear in the JSON, copied exactly; never estimate, round differently or invent a number. "
       "Cite the trade as [trade:<trade_id>]. No hype, no emojis, no financial advice disclaimers.")


def _ai_trade(f: dict, ns: list[dict]) -> str | None:
    from core import llm
    if not llm.available():
        return None
    data = {"facts": f, "notes": [{"title": n["title"], "text": n["text"]} for n in ns]}
    txt = llm.ask(json.dumps(data, default=str), system=SYS, max_tokens=400)
    if txt and grounded(txt, data, [f["trade_id"]]):
        return txt.strip()
    if txt:
        log("THESIS", f"journal review for {f['trade_id']} dropped: Claude used a number that isn't in the data", "warn")
    return None


COACH_SYS = ("You are a blunt memecoin trading coach. You get the user's overall record, their mistake totals and the patterns code "
             "found in their closed trades. Write 3-5 bullets ('- '), most costly first: the habit, the evidence, the fix. Every bullet "
             "MUST cite at least one trade from the data as [trade:<id>]. Use ONLY numbers that appear in the JSON, copied exactly.")


def coach(force: bool = False) -> dict:
    """The whole-journal critique: template always, Claude's version when keyed (cached until the data changes, max hourly)."""
    _, fs = _closed_facts()
    pats, mis = patterns(fs), mistakes(fs)
    lines = []
    for m in sorted(mis, key=lambda m: (-m["trades"], m["pnl_sol"]))[:3]:  # the habits you repeat most
        lines.append(f"{m['title']}: {m['trades']} trade{'s' if m['trades'] != 1 else ''}, {m['pnl_sol']:+.3f} SOL on them. " +
                     " ".join(f"[trade:{i}]" for i in m["trade_ids"][:3]))
    for p in pats["patterns"][:3]:
        lines.append(p["text"] + " " + " ".join(f"[trade:{i}]" for i in p["trade_ids"][:3]))
    out = {"overall": pats["overall"], "patterns": pats["patterns"], "pattern_note": pats.get("note"), "mistakes": mis,
           "template": lines, "ai": None}
    from core import llm
    if not llm.available() or not fs:
        return out
    db = get_db()
    data = {"overall": pats["overall"], "mistakes": [{k: m[k] for k in ("title", "trades", "pnl_sol")} | {"trade_ids": m["trade_ids"][:5]} for m in mis[:6]],
            "patterns": [{k: p[k] for k in ("text", "tone")} | {"trade_ids": p["trade_ids"][:5]} for p in pats["patterns"][:8]]}
    key = hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    cached = db.kv_get("journal_coach") or {}
    if cached.get("key") == key or (not force and time.time() - cached.get("ts", 0) < 3600 and cached.get("text")):
        out["ai"] = cached.get("text")
        return out
    txt = llm.ask(json.dumps(data), system=COACH_SYS, max_tokens=700)
    ids = sorted({i for m in data["mistakes"] for i in m["trade_ids"]} | {i for p in data["patterns"] for i in p["trade_ids"]})
    if txt and grounded(txt, data, []) and any(f"trade:{i}" in txt for i in ids):
        db.kv_set("journal_coach", {"key": key, "ts": int(time.time()), "text": txt.strip()})
        out["ai"] = txt.strip()
    elif txt:
        log("THESIS", "journal coach dropped: Claude used a number that isn't in the data", "warn")
    return out


def ensure_tables():
    get_db().x("CREATE TABLE IF NOT EXISTS j_reviews (trade_id TEXT PRIMARY KEY, key TEXT, ts INTEGER, ai TEXT)")
    get_db().x("CREATE TABLE IF NOT EXISTS j_checks (mint TEXT PRIMARY KEY, ts INTEGER, data TEXT)")


def check_due(limit: int = 4) -> int:
    """Fake checks for coins YOU traded that the scanner never checked (it only checks coins that ran). Newest trades first;
    a coin still 'analyzing' is re-checked after 6h, a verdict is kept for a week."""
    from core import journal
    from core.pipeline import check_coins
    ensure_tables()
    db = get_db()
    now = int(time.time())
    seen = {r["mint"]: (r["ts"], json.loads(r["data"]).get("is_real")) for r in db.q("SELECT mint, ts, data FROM j_checks")}
    todo = []
    for t in journal.trades(limit=400):
        m = t["mint"]
        if m in todo or (get_db().get_coin(m) or {}).get("is_real") is not None:
            continue
        ts, real = seen.get(m, (0, None))
        if now - ts > (6 * 3600 if real is None else 7 * 86400):
            todo.append(m)
        if len(todo) >= limit:
            break
    if not todo:
        return 0
    base = [{**(db.get_coin(m) or {}), "mint": m} for m in todo]
    res = check_coins(base)
    keep = ("is_real", "fake", "signals", "themes", "primary_catalyst", "ath_mcap", "name", "symbol", "image")
    for m, c in res.items():
        db.x("INSERT OR REPLACE INTO j_checks(mint,ts,data) VALUES(?,?,?)",
             (m, now, json.dumps({k: c.get(k) for k in keep}, default=str)))
    log("FEES", f"journal: checked {len(res)} of your coins for fakes")
    return len(res)


def review_due(limit: int = 10) -> int:
    try:
        check_due()
    except Exception as e:
        log("FEES", f"journal coin check: {e}", "warn")
    return _ai_due(limit)


def _ai_due(limit: int = 10) -> int:
    """Background: Claude's write-up for the newest closed trades whose numbers changed (only with a key)."""
    from core import journal, llm
    ensure_tables()
    if not llm.available():
        return 0
    db = get_db()
    done = {r["trade_id"]: r["key"] for r in db.q("SELECT trade_id, key FROM j_reviews")}
    n = 0
    for t in journal.trades("closed", limit=200):
        if n >= limit:
            break
        f = facts(t)
        ns = notes(f)
        k = _key(f, ns)
        if done.get(t["id"]) == k or not t.get("market"):
            continue
        db.x("INSERT OR REPLACE INTO j_reviews(trade_id,key,ts,ai) VALUES(?,?,?,?)", (t["id"], k, int(time.time()), _ai_trade(f, ns)))
        n += 1
    return n

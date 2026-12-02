"""History sync: every transaction back to the wallet's first, even when Helius returns short pages, 'continue from' replies,
or the app was off long enough that the newest trades don't fit in one pass."""
import pytest

import core.db as dbmod
from core import journal
from core.journal import LAMPORTS

W = "Me11111111111111111111111111111111111111111"
MINT = "Coin1111111111111111111111111111111111pump"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    d = dbmod.DB(tmp_path / "j.db")
    monkeypatch.setattr(dbmod, "_DB", d)
    monkeypatch.setattr(journal, "conf", lambda: {"dust_pct": 1.0, "forward_pages": 3, "backfill_pages_per_run": 5,
                                                  "enrich_per_run": 1, "sync_every_s": 1, "min_trade_sol": 0})
    journal.ensure_tables()
    journal.add_wallet(W)
    return d


def tx(i):  # tx i: a buy (even) or sell (odd) of 1000 tokens; higher i = newer
    side = 1 if i % 2 == 0 else -1
    return {"signature": f"sig{i:05d}", "timestamp": 1_700_000_000 + i * 60, "fee": 5000, "feePayer": W, "source": "PUMP_FUN",
            "accountData": [{"account": W, "nativeBalanceChange": int(-side * 0.1 * LAMPORTS),
                             "tokenBalanceChanges": [{"userAccount": W, "tokenAccount": "TA", "mint": MINT,
                                                      "rawTokenAmount": {"tokenAmount": str(side * 1000 * 10 ** 6), "decimals": 6}}]}],
            "nativeTransfers": [], "tokenTransfers": []}


class Chain:
    """A fake Helius: `n` txs, pages of `size`, with some pages short and a 'continue from' hole."""
    def __init__(self, n, size=10, short_every=2, hole=None):
        self.txs = [tx(i) for i in range(n - 1, -1, -1)]  # newest first
        self.size, self.short_every, self.hole, self.calls = size, short_every, hole or set(), 0

    def page(self, address, before):
        self.calls += 1
        start = 0 if before is None else next(i for i, t in enumerate(self.txs) if t["signature"] == before) + 1
        if start in self.hole:  # Helius: "no parsable txs here, continue with before=<sig>"
            return [], self.txs[start + self.size - 1]["signature"], False
        chunk = self.txs[start:start + self.size]
        if self.short_every and (start // self.size) % self.short_every == 1:
            chunk = chunk[:self.size - 3]  # short page in the MIDDLE of history (failed txs dropped)
        if not chunk:
            return [], None, True
        return chunk, chunk[-1]["signature"], False


def sigs(d):
    return {r["sig"] for r in d.q("SELECT sig FROM j_swaps WHERE wallet=?", (W,))}


def run_until_done(chain, d, max_runs=50):
    for _ in range(max_runs):
        journal.sync_wallet(W, page=chain.page)
        if d.q("SELECT backfill_done FROM j_wallets WHERE address=?", (W,))[0]["backfill_done"]:
            return
    raise AssertionError("backfill never finished")


def test_short_pages_do_not_stop_the_backfill(db):
    ch = Chain(200, size=10, short_every=2)
    run_until_done(ch, db)
    # a short page just means the next page starts earlier: every tx is stored, back to the very first one
    assert sigs(db) == {f"sig{i:05d}" for i in range(200)}


def test_continue_from_hole_is_followed(db):
    ch = Chain(120, size=10, short_every=0, hole={60})
    run_until_done(ch, db)
    assert "sig00000" in sigs(db)
    assert len(sigs(db)) == 110  # everything except the hole


def test_gap_after_app_was_off_is_filled(db):
    ch = Chain(100, size=10, short_every=0)
    run_until_done(ch, db)
    assert len(sigs(db)) == 100
    newer = Chain(200, size=10, short_every=0)  # 100 new trades happened while the app was off (more than 3 pages)
    for _ in range(5):
        journal.sync_wallet(W, page=newer.page)
    assert sigs(db) == {f"sig{i:05d}" for i in range(200)}


def test_trades_from_before_the_journal_existed_count(db, monkeypatch):
    monkeypatch.setattr(journal, "sol_usd_at", lambda ts: 150.0)
    ch = Chain(40, size=10, short_every=2)
    run_until_done(ch, db)
    journal.rebuild()
    s = journal.summary()
    assert s["closed"] >= 15 and s["orphans"]["count"] == 0

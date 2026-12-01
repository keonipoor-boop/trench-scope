"""TRENCH JOURNAL phase 1: swap parsing, trade grouping and PnL math.

The transaction fixtures have the exact shape Helius' enhanced-transactions API returns (accountData with
nativeBalanceChange + tokenBalanceChanges, nativeTransfers, tokenTransfers, fee, feePayer); the amounts are written by hand
so every expected number can be checked with a calculator. Run: python -m pytest tests -q"""
import pytest

from core.journal import LAMPORTS, WSOL, USDC, group_trades, looks_secret, parse_tx

ME = "Me11111111111111111111111111111111111111111"
ME2 = "Me22222222222222222222222222222222222222222"
FRIEND = "Fr11111111111111111111111111111111111111111"
MINT = "Coin1111111111111111111111111111111111pump"
JITO = "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5"


def tx(sig, ts, wallet, sol_change, tok_change, decimals=6, fee=5000, tip=0, mint=MINT, extra_tokens=(), transfers=(), source="PUMP_FUN"):
    """A Helius enhanced transaction: the wallet's SOL change is already net of fee + tip (as on chain)."""
    tb = [{"userAccount": wallet, "tokenAccount": "TA" + wallet[:6], "mint": mint,
           "rawTokenAmount": {"tokenAmount": str(int(round(tok_change * 10 ** decimals))), "decimals": decimals}}]
    for m, amt, dec in extra_tokens:
        tb.append({"userAccount": wallet, "tokenAccount": "TB", "mint": m, "rawTokenAmount": {"tokenAmount": str(int(amt * 10 ** dec)), "decimals": dec}})
    return {"signature": sig, "timestamp": ts, "fee": fee, "feePayer": wallet, "source": source, "transactionError": None,
            "accountData": [{"account": wallet, "nativeBalanceChange": int(round(sol_change * LAMPORTS)), "tokenBalanceChanges": tb}],
            "nativeTransfers": [{"fromUserAccount": wallet, "toUserAccount": JITO, "amount": tip}] if tip else [],
            "tokenTransfers": list(transfers)}


def swaps(*txs, wallet=ME):
    out = []
    for t in txs:
        w = t["accountData"][0]["account"]
        out += [{**s, "wallet": w} for s in parse_tx(t, w)]
    return out


# ------------------------------------------------------------------ parsing
def test_parse_buy_net_of_fee_and_tip():
    # paid 1 SOL to the curve + 0.000005 network fee + 0.001 Jito tip -> wallet went down 1.001005
    s = parse_tx(tx("b1", 100, ME, -1.001005, 1_000_000, tip=1_000_000), ME)[0]
    assert s["side"] == "buy" and s["tokens"] == 1_000_000
    assert s["sol"] == pytest.approx(1.001005)  # cost basis includes every fee
    assert s["fee_sol"] == pytest.approx(0.000005) and s["tip_sol"] == pytest.approx(0.001)
    assert s["price_sol"] == pytest.approx(1.001005e-6)


def test_parse_sell_and_wsol_counts_as_sol():
    t = tx("s1", 200, ME, -0.000005, -500_000, extra_tokens=[(WSOL, 0.75, 9)], source="JUPITER")
    s = parse_tx(t, ME)[0]
    assert s["side"] == "sell" and s["sol"] == pytest.approx(0.749995)


def test_parse_usdc_quoted_buy():
    t = tx("u1", 300, ME, -0.000005, 2_000, extra_tokens=[(USDC, -50, 6)], source="JUPITER")
    s = parse_tx(t, ME)[0]
    assert s["side"] == "buy" and s["quote"] == "USD" and s["quote_amount"] == pytest.approx(50) and s["sol"] is None


def test_parse_transfer_in_and_failed_tx():
    t = tx("x1", 400, ME, 0, 10_000, fee=0, transfers=[{"mint": MINT, "fromUserAccount": FRIEND, "toUserAccount": ME}])
    t["feePayer"] = FRIEND
    s = parse_tx(t, ME)[0]
    assert s["side"] == "xfer_in" and s["peer"] == FRIEND
    bad = tx("f1", 500, ME, -0.000005, 0)
    bad["transactionError"] = {"InstructionError": [2, {"Custom": 6001}]}
    assert parse_tx(bad, ME) == []


# ------------------------------------------------------------------ grouping + PnL
def test_multi_buy_average_cost_and_partial_sells():
    s = swaps(
        tx("b1", 100, ME, -1.0, 1_000_000, fee=0),        # 1 SOL for 1M  (1.0e-6)
        tx("b2", 200, ME, -3.0, 1_000_000, fee=0),        # 3 SOL for 1M  (3.0e-6)  -> avg cost 2 SOL / 1M
        tx("s1", 300, ME, +3.0, -500_000, fee=0),         # sell 0.5M for 3 SOL: basis 1.0 -> +2.0
        tx("s2", 400, ME, +1.5, -1_500_000, fee=0),       # sell rest 1.5M for 1.5: basis 3.0 -> -1.5
    )
    trades, orphans = group_trades(s, {ME})
    assert len(trades) == 1 and not orphans
    t = trades[0]
    assert t["status"] == "closed" and t["buys"] == 2 and t["sells"] == 2
    assert t["invested_sol"] == pytest.approx(4.0) and t["returned_sol"] == pytest.approx(4.5)
    assert t["realized_sol"] == pytest.approx(0.5)
    assert t["roi_pct"] == pytest.approx(12.5) and t["win"] is True
    assert t["hold_s"] == 300 and t["entry_price_sol"] == pytest.approx(1e-6)


def test_partial_sell_leaves_open_position():
    s = swaps(tx("b1", 100, ME, -2.0, 1_000_000, fee=0), tx("s1", 200, ME, +1.5, -250_000, fee=0))
    t = group_trades(s, {ME})[0][0]
    assert t["status"] == "open"
    assert t["realized_sol"] == pytest.approx(1.0)            # 1.5 - 0.5 basis
    assert t["open_tokens"] == pytest.approx(750_000) and t["cost_left_sol"] == pytest.approx(1.5)


def test_reentry_after_close_is_a_new_trade():
    s = swaps(tx("b1", 100, ME, -1, 1000, fee=0), tx("s1", 200, ME, +0.5, -1000, fee=0),
              tx("b2", 900, ME, -2, 1000, fee=0), tx("s2", 950, ME, +4, -1000, fee=0))
    trades, _ = group_trades(s, {ME})
    assert len(trades) == 2
    first, second = sorted(trades, key=lambda t: t["first_ts"])
    assert first["realized_sol"] == pytest.approx(-0.5) and not first["win"]
    assert second["realized_sol"] == pytest.approx(2.0) and second["win"]
    assert first["id"] != second["id"]


def test_dust_closes_the_trade():
    # sold 99.5% -> the 0.5% left is dust (< 1% of the peak): the trade is closed
    s = swaps(tx("b1", 100, ME, -1, 1_000_000, fee=0), tx("s1", 200, ME, +2, -995_000, fee=0))
    t = group_trades(s, {ME})[0][0]
    assert t["status"] == "closed" and t["dust_tokens"] == pytest.approx(5_000)
    assert t["realized_sol"] == pytest.approx(2 - 0.995)


def test_two_own_wallets_merge_and_internal_transfer_is_ignored():
    move_out = tx("m1", 150, ME, 0, -1_000_000, transfers=[{"mint": MINT, "fromUserAccount": ME, "toUserAccount": ME2}])
    move_in = tx("m1", 150, ME2, 0, 1_000_000, fee=0, transfers=[{"mint": MINT, "fromUserAccount": ME, "toUserAccount": ME2}])
    move_in["feePayer"] = ME
    s = swaps(tx("b1", 100, ME, -1, 1_000_000, fee=0), move_out, move_in, tx("s1", 200, ME2, +3, -1_000_000, fee=0))
    trades, orphans = group_trades(s, {ME, ME2})
    assert len(trades) == 1 and not orphans
    t = trades[0]
    assert t["realized_sol"] == pytest.approx(2.0) and t["wallets"] == sorted([ME, ME2])


def test_airdrop_is_free_and_transfer_out_leaves_at_cost():
    gift = tx("a1", 100, ME, 0, 1000, fee=0, transfers=[{"mint": MINT, "fromUserAccount": FRIEND, "toUserAccount": ME}])
    gift["feePayer"] = FRIEND
    t = group_trades(swaps(gift, tx("s1", 200, ME, +0.3, -1000, fee=0)), {ME})[0][0]
    assert t["invested_sol"] == 0 and t["realized_sol"] == pytest.approx(0.3) and t["received_free"] == 1000

    give = tx("g1", 150, ME, 0, -500, transfers=[{"mint": MINT, "fromUserAccount": ME, "toUserAccount": FRIEND}])
    t = group_trades(swaps(tx("b1", 100, ME, -1, 1000, fee=0), give, tx("s1", 200, ME, +1, -500, fee=0)), {ME})[0][0]
    assert t["sent_out_cost"] == pytest.approx(0.5)            # half the bag left at cost
    assert t["realized_sol"] == pytest.approx(0.5)             # 1.0 - 0.5 basis on the half that was sold


def test_sell_without_a_buy_is_an_orphan_never_guessed():
    trades, orphans = group_trades(swaps(tx("s1", 200, ME, +1, -1000, fee=0)), {ME})
    assert trades == [] and len(orphans) == 1


def test_fees_are_inside_pnl_and_also_reported():
    s = swaps(tx("b1", 100, ME, -1.001005, 1000, tip=1_000_000), tx("s1", 200, ME, +0.998995, -1000, tip=1_000_000))
    t = group_trades(s, {ME})[0][0]
    assert t["realized_sol"] == pytest.approx(0.998995 - 1.001005)
    assert t["fees_sol"] == pytest.approx(2 * (0.000005 + 0.001))


def test_usd_pnl_uses_price_at_each_sell():
    s = swaps(tx("b1", 100, ME, -1, 1000, fee=0), tx("s1", 200, ME, +2, -500, fee=0), tx("s2", 300, ME, +1, -500, fee=0))
    t = group_trades(s, {ME}, sol_usd=lambda ts: {200: 100.0, 300: 200.0}[ts])[0][0]
    assert t["realized_sol"] == pytest.approx(2.0)
    assert t["realized_usd"] == pytest.approx(1.5 * 100 + 0.5 * 200)


def test_order_independent():
    a = swaps(tx("b1", 100, ME, -1, 1000, fee=0), tx("s1", 200, ME, +2, -1000, fee=0))
    assert group_trades(list(reversed(a)), {ME})[0][0]["realized_sol"] == pytest.approx(1.0)


# ------------------------------------------------------------------ never a secret
def test_rejects_private_keys_and_seed_phrases():
    assert looks_secret("4" * 88)
    assert looks_secret("[" + ",".join(["12"] * 64) + "]")
    assert looks_secret("abandon " * 11 + "about")
    assert not looks_secret("7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU")


# ------------------------------------------------------------------ PnL chart windows
def test_pnl_chart_counts_each_sell_in_its_own_window(monkeypatch):
    import core.journal as j
    monkeypatch.setattr(j, "sol_usd_at", lambda ts: 100.0)
    now = 10 * 86400
    s = swaps(tx("b1", now - 3 * 86400, ME, -2, 1000, fee=0),          # bought 3 days ago
              tx("s1", now - 2 * 86400, ME, +2, -500, fee=0),          # +1 two days ago (outside 1D, inside 7D)
              tx("s2", now - 3600, ME, +0.5, -500, fee=0))             # -0.5 an hour ago (inside 1D)
    trades, _ = group_trades(s, {ME})
    d1 = j.pnl_chart("1d", now=now, trade_list=trades)
    d7 = j.pnl_chart("7d", now=now, trade_list=trades)
    assert d1["realized_sol"] == pytest.approx(-0.5) and d1["sells"] == 1
    assert d7["realized_sol"] == pytest.approx(0.5) and d7["sells"] == 2
    assert d7["series"][-1]["cum"] == pytest.approx(0.5)
    assert d1["realized_usd"] == pytest.approx(-50)
    assert d7["closed"] == 1 and d7["win_rate"] == 100.0

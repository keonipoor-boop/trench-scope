"""Journal critiques: the rules, the patterns and the guard that throws away AI text with made-up numbers."""
from core.journal_review import grounded, notes, patterns


def F(**kw):
    base = {"trade_id": "abc123", "symbol": "TST", "status": "closed", "win": False, "invested_sol": 1.0, "realized_sol": -0.5,
            "roi_pct": -50.0, "hold_min": 40.0, "buys": 1, "sells": 1, "first_sell_after_min": 40.0, "entry_mcap": 20000,
            "exit_mcap": 10000, "max_mcap_hold": 21000, "min_mcap_hold": 9000, "max_x_from_entry": 1.05, "max_drawdown_pct": 55.0,
            "peak_capture_pct": 47.6, "max_mcap_after_24h": None, "after_exit_x": None, "size_pct_wallet": 5.0, "fees_pct": 0.5,
            "added_lower": False, "added_higher": False, "coin_real": True, "coin_fake": None, "themes": [], "hour": 14}
    base.update(kw)
    return base


def keys(f):
    return {n["key"] for n in notes(f)}


def test_sold_early():
    f = F(win=True, realized_sol=0.4, roi_pct=40.0, exit_mcap=28000, after_exit_x=3.2, max_mcap_after_24h=89600, max_x_from_entry=1.5)
    assert "sold_early" in keys(f)


def test_bought_fake():
    ns = notes(F(coin_real=False, coin_fake="fees too low for the volume (wash traded)"))
    n = [x for x in ns if x["key"] == "bought_fake"][0]
    assert "wash traded" in n["text"] and n["tone"] == "mistake"


def test_bought_top_and_no_stop():
    assert {"bought_top", "no_stop"} <= keys(F())


def test_gave_back_a_winner():
    assert "gave_back" in keys(F(max_x_from_entry=2.4, roi_pct=-12.0, realized_sol=-0.12))


def test_averaged_down_oversized_fees():
    k = keys(F(added_lower=True, buys=3, size_pct_wallet=32.0, fees_pct=4.1))
    assert {"averaged_down", "oversized", "fee_drag"} <= k


def test_good_moves():
    assert "good_exit" in keys(F(win=True, roi_pct=80.0, realized_sol=0.8, peak_capture_pct=91.0, max_x_from_entry=1.9))
    assert "cut_fast" in keys(F(roi_pct=-12.0, realized_sol=-0.12, hold_min=6.0, max_x_from_entry=1.2))


def test_open_trade_gets_no_exit_critique():
    assert not ({"sold_early", "no_stop", "bought_top"} & keys(F(status="open", roi_pct=None)))


def test_patterns_cite_the_trades():
    fs = []
    for i in range(6):  # big entries lose
        fs.append(F(trade_id=f"big{i}", entry_mcap=150000, win=False, realized_sol=-0.4, roi_pct=-40.0))
    for i in range(6):  # small entries win
        fs.append(F(trade_id=f"sml{i}", entry_mcap=8000, win=True, realized_sol=0.6, roi_pct=60.0))
    p = patterns(fs)
    bad = [x for x in p["patterns"] if x["bucket"] == "over $100k"][0]
    assert bad["tone"] == "bad" and bad["n"] == 6 and bad["win_rate"] == 0.0
    assert set(bad["trade_ids"]) == {f"big{i}" for i in range(6)}


def test_grounded_rejects_invented_numbers():
    data = {"facts": {"trade_id": "abc123", "roi_pct": -50.0, "after_exit_x": 3.2}}
    assert grounded("You closed at -50.0% and it then did 3.2x [trade:abc123].", data, ["abc123"])
    assert not grounded("You closed at -50.0%, a 70% stop would have saved you [trade:abc123].", data, ["abc123"])
    assert not grounded("You closed at -50.0%.", data, ["abc123"])  # no citation

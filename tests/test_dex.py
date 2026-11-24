import time

import pytest

from app import dex
from app.dex import DexRadar, price_impact, rug_verdict, screen
from app.paper import PaperEngine, Store, START_BALANCE, estimate_book_slippage
from tests.test_brain import breakout_candles, make_candles

NOW = 1_800_000_000.0


def pair(token="TOK", price=0.01, liquidity=100_000, vol_h1=200_000, buys=80, sells=30,
         ch_m5=3, ch_h1=25, age=3600, fdv=2_000_000):
    return {"chainId": "solana", "pairAddress": "P" + token, "url": "https://dexscreener.com/x",
            "baseToken": {"address": token, "symbol": token}, "priceUsd": str(price),
            "liquidity": {"usd": liquidity}, "volume": {"h1": vol_h1},
            "txns": {"m5": {"buys": buys, "sells": sells}}, "priceChange": {"m5": ch_m5, "h1": ch_h1},
            "pairCreatedAt": (NOW - age) * 1000, "fdv": fdv}


SAFE = {"score_normalised": 120, "lpLockedPct": 99, "risks": []}


def radar(tmp_path, log):
    return DexRadar(str(tmp_path / "dex.sqlite3"), lambda *a, **k: log.append(a))


def test_screen_filters_and_scores():
    assert screen(pair(), NOW)[0]
    assert not screen(pair(liquidity=5_000), NOW)[0]
    assert not screen(pair(age=60), NOW)[0]
    assert not screen(pair(ch_h1=300), NOW)[0]
    assert not screen(pair(buys=10, sells=40), NOW)[0]
    assert not screen({**pair(), "chainId": "ethereum"}, NOW)[0]


def test_rug_check_blocks_dangerous_tokens():
    assert rug_verdict(SAFE)[0]
    assert not rug_verdict(None)[0]
    assert not rug_verdict({"risks": [{"name": "Mint Authority still enabled", "level": "warn"}]})[0]
    assert not rug_verdict({"risks": [{"name": "Honeypot", "level": "danger"}]})[0]
    assert not rug_verdict({"lpLockedPct": 20, "risks": []})[0]


def test_price_impact_grows_with_size():
    assert price_impact(100, 100_000) < 0.01
    assert price_impact(5_000, 100_000) > 0.05


def test_buys_only_after_rug_check_and_respects_size_caps(tmp_path):
    log = []
    r = radar(tmp_path, log)
    r.store.update(enabled=1)
    r.process({"TOK": pair()}, {}, NOW)
    assert r.store.positions() == []                     # not checked yet -> no trade
    r.process({"TOK": pair()}, {"TOK": {"risks": [{"name": "Freeze Authority", "level": "warn"}]}}, NOW)
    assert r.store.positions() == []
    r.process({"TOK": pair()}, {"TOK": SAFE}, NOW)
    pos = r.store.positions()[0]
    assert pos["cost"] <= dex.DEX_START * dex.POSITION_FRACTION + 1e-9
    assert log[-1][1] == "BUY"


def test_exits_on_stop_loss_and_liquidity_pull(tmp_path):
    log = []
    r = radar(tmp_path, log)
    r.store.update(enabled=1)
    r.process({"TOK": pair()}, {"TOK": SAFE}, NOW)
    r.process({"TOK": pair(price=0.0080)}, {}, NOW + 60)
    assert r.store.positions() == []
    assert "zarar kes" in r.store.trades()[0]["reason"]
    r.process({"AAA": pair("AAA")}, {"AAA": SAFE}, NOW + 120)
    r.process({"AAA": pair("AAA", liquidity=20_000)}, {}, NOW + 180)
    assert "likidite" in r.store.trades()[0]["reason"]


def test_half_the_money_lost_cancels_the_radar(tmp_path):
    log = []
    r = radar(tmp_path, log)
    r.store.update(enabled=1, cash=400.0)               # simulate earlier losses
    r.process({"TOK": pair()}, {"TOK": SAFE}, NOW)
    state = r.store.state()
    assert state["cancelled"] == 1 and state["enabled"] == 0
    assert log[-1][1] == "KILL"
    r.process({"TOK": pair()}, {"TOK": SAFE}, NOW + 60)
    assert r.store.positions() == []                     # stays cancelled


def test_book_slippage_estimate():
    book = {"bids": [[99.9, 10]], "asks": [[100.1, 1], [100.5, 1], [101.0, 100]]}
    small = estimate_book_slippage(book, 50)
    large = estimate_book_slippage(book, 5_000)
    assert 0 < small < large
    assert estimate_book_slippage({"bids": [[1, 1]], "asks": [[1.01, 1]]}, 1_000) is None


def test_thin_book_is_rejected_with_reason(tmp_path):
    engine = PaperEngine(Store(str(tmp_path / "p.sqlite3")))
    btc = make_candles(drift=0.0005, seed=9, start=60000)
    thin = {"bids": [[1.0, 1]], "asks": [[1.5, 1]]}
    engine._process({"BTCUSDT": btc, "AAAUSDT": breakout_candles()}, [], time.time(), books={"AAAUSDT": thin})
    assert engine.store.positions() == []
    assert any("kayma" in d["reason"] for d in engine.decisions)


def test_main_engine_kill_switch(tmp_path):
    engine = PaperEngine(Store(str(tmp_path / "p.sqlite3")))
    engine.store.update_state(cash=START_BALANCE * 0.45, enabled=1, peak_equity=START_BALANCE * 0.45)
    btc = make_candles(drift=0.0005, seed=9, start=60000)
    engine._process({"BTCUSDT": btc, "AAAUSDT": breakout_candles()}, [], time.time())
    assert engine.store.state()["enabled"] == 0
    assert engine.store.positions() == []
    assert engine.decisions[0]["action"] == "KILL"

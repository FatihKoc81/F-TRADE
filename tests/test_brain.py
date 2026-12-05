import math
import random
import sqlite3
import time

import pytest

from app import brain
from app.paper import PaperEngine, Store, START_BALANCE


def make_candles(n=260, start=100.0, drift=0.0008, noise=0.002, seed=1, t0=1_700_000_000_000,
                 volume=1000.0):
    rng = random.Random(seed)
    rows, price = [], start
    for i in range(n):
        o = price
        c = o * (1 + drift + rng.gauss(0, noise))
        h = max(o, c) * (1 + abs(rng.gauss(0, noise / 2)))
        l = min(o, c) * (1 - abs(rng.gauss(0, noise / 2)))
        ot = t0 + i * 300_000
        rows.append([ot, o, h, l, c, volume * (1 + rng.random() * 0.2), ot + 299_999])
        price = c
    return rows


def breakout_candles():
    """Gentle uptrend whose last candle breaks the 20-bar high on 3x volume."""
    up = make_candles(drift=0.0003, noise=0.003, seed=3)
    prev_high = max(r[2] for r in up[-21:-1])
    last = up[-1]
    up[-1] = [last[0], last[1], prev_high * 1.008, last[3], prev_high * 1.006, last[5] * 3, last[6]]
    return up


def test_indicator_series_are_bounded_and_aligned():
    rows = make_candles()
    f = brain.features(rows)
    assert len(f["ema200"]) == len(rows)
    assert f["ema200"][198] is None and f["ema200"][199] is not None
    assert all(0 <= x <= 100 for x in f["rsi"] if x is not None)
    assert all(x > 0 for x in f["atr"] if x is not None)


def test_uptrend_produces_buy_and_downtrend_is_filtered():
    up = breakout_candles()
    result = brain.evaluate(up, {s: 1.0 for s in brain.STRATEGIES}, dict(brain.DEFAULT_PARAMS))
    assert result["signal"] == "BUY"
    assert {"trend", "breakout"} <= set(result["strategies"])
    # The same setup is rejected once the learner has punished every voting bot.
    weak = brain.evaluate(up, {s: 0.25 for s in brain.STRATEGIES}, dict(brain.DEFAULT_PARAMS))
    assert weak["signal"] == "WAIT" and weak["reason"].startswith("weak:")
    down = make_candles(drift=-0.0012, seed=4)
    assert brain.evaluate(down, {}, dict(brain.DEFAULT_PARAMS))["signal"] == "WAIT"


def test_insufficient_history_waits():
    assert brain.evaluate([], {}, dict(brain.DEFAULT_PARAMS))["signal"] == "WAIT"


def test_weights_need_evidence_and_are_bounded():
    assert brain.strategy_weight(0, 0) == pytest.approx(1.0)
    assert brain.strategy_weight(30, 30) > brain.strategy_weight(3, 3) > 1.0
    assert brain.strategy_weight(1000, -5000) == brain.WEIGHT_MIN
    assert brain.strategy_weight(1000, 5000) == brain.WEIGHT_MAX


def test_trailing_stop_locks_breakeven_then_trails():
    pos = {"entry": 100.0, "stop": 98.0, "initial_stop": 98.0, "target": 110.0, "highest": 100.0}
    assert brain.step_exit(pos, [0, 100, 102.5, 100.5, 102], 1.0, 2.0) == (None, None)
    assert pos["stop"] >= 100.2  # breakeven + fees after +1R
    brain.step_exit(pos, [0, 102, 106, 103, 105], 1.0, 2.0)
    assert pos["stop"] == pytest.approx(104.0)  # chandelier: highest - 2 ATR
    price, reason = brain.step_exit(pos, [0, 105, 105, 103.5, 104], 1.0, 2.0)
    assert reason == "trail_stop" and price == pytest.approx(104.0)


def test_stop_checked_before_target_and_gaps_fill_at_open():
    pos = {"entry": 100.0, "stop": 98.0, "initial_stop": 98.0, "target": 104.0, "highest": 100.0}
    assert brain.step_exit(dict(pos), [0, 100, 105, 97, 101], 1.0, 2.0)[1] == "stop_loss"
    assert brain.step_exit(dict(pos), [0, 95, 96, 94, 95], 1.0, 2.0)[0] == 95


def test_trade_r_includes_costs():
    assert brain.trade_r(100, 100, 98) < 0
    assert brain.trade_r(100, 104, 98) == pytest.approx((104 * 0.9995 * 0.999 - 100.1) / 2)


def test_optimizer_reports_and_never_adopts_unvalidated_params():
    datasets = [make_candles(n=900, drift=d, noise=0.003, seed=s)
                for s, d in ((11, 0.0006), (12, -0.0004), (13, 0.0002))]
    report = brain.optimize(datasets, {s: 1.0 for s in brain.STRATEGIES}, dict(brain.DEFAULT_PARAMS))
    assert set(report["params"]) == set(brain.DEFAULT_PARAMS)
    assert report["symbols"] == 3
    if report["adopted"]:
        assert report["test"]["expectancy_r"] > 0
    else:
        assert report["params"] == brain.DEFAULT_PARAMS


def _engine(tmp_path):
    return PaperEngine(Store(str(tmp_path / "paper.sqlite3")))


def test_engine_cycle_buys_manages_and_learns(tmp_path):
    engine = _engine(tmp_path)
    up = breakout_candles()
    btc = make_candles(drift=0.0005, seed=9, start=60000)
    engine._process({"BTCUSDT": btc, "AAAUSDT": up}, [], time.time())
    positions = engine.store.positions()
    assert [p["symbol"] for p in positions] == ["AAAUSDT"]
    pos = positions[0]
    assert "breakout" in pos["strategies"] and pos["risk_usdt"] > 0
    assert pos["qty"] * pos["entry"] <= START_BALANCE * 0.2 + 1e-6
    status = engine.status()
    assert status["equity_usdt"] == pytest.approx(
        status["cash_usdt"] + status["positions_value_usdt"], abs=1e-3)

    # Next candle crashes through the stop: position closes and the learner records a loss.
    crash_t = up[-1][0] + 300_000
    crash = [crash_t, pos["entry"], pos["entry"], pos["stop"] * 0.98, pos["stop"] * 0.985, 5000, crash_t + 299_999]
    engine._process({"BTCUSDT": btc, "AAAUSDT": up[1:] + [crash]}, [], time.time())
    assert engine.store.positions() == []
    sell = engine.store.trades()[0]
    assert sell["side"] == "SELL" and sell["reason"] == "stop_loss" and sell["r_multiple"] < 0
    stats = engine.store.strategy_stats()["breakout"]
    assert stats["n"] == 1 and stats["wins"] == 0
    assert engine.store.weights()["breakout"] < 1.0
    assert engine.store.state()["risk_mult"] < 1.0


def test_reset_keeps_learning(tmp_path):
    engine = _engine(tmp_path)
    with engine.store.connect() as db:
        db.execute("UPDATE strategy_stats SET n=5, sum_r=4 WHERE name='trend'")
        db.execute("UPDATE state SET cash=10")
    engine.store.reset_account()
    assert engine.store.state()["cash"] == START_BALANCE
    assert engine.store.strategy_stats()["trend"]["n"] == 5


def test_drawdown_halt_expires_and_rebases_peak(tmp_path):
    engine = _engine(tmp_path)
    engine.store.update_state(cash=850.0, peak_equity=1000.0)
    btc = make_candles(drift=-0.001, seed=5, start=60000)
    now = time.time()
    engine._process({"BTCUSDT": btc}, [], now)
    state = engine.store.state()
    assert state["halt_reason"] == "drawdown" and state["halted_until"] > now
    engine._process({"BTCUSDT": btc}, [], now + 7 * 3600)
    state = engine.store.state()
    assert state["halted_until"] == 0 and state["peak_equity"] == pytest.approx(850.0)
    assert state["risk_mult"] <= 0.5


def test_migrates_v14_database(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), cash REAL NOT NULL,
        enabled INTEGER NOT NULL, peak_equity REAL NOT NULL, day_key TEXT NOT NULL,
        day_start_equity REAL NOT NULL, last_cycle REAL, last_error TEXT)""")
    db.execute("""CREATE TABLE positions (symbol TEXT PRIMARY KEY, qty REAL NOT NULL,
        entry REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL, opened REAL NOT NULL)""")
    db.execute("INSERT INTO state VALUES(1, 500, 1, 1000, '2026-11-23', 1000, NULL, NULL)")
    db.execute("INSERT INTO positions VALUES('ADAUSDT', 10, 1.0, 0.9, 1.2, 1700000000)")
    db.commit(); db.close()
    store = Store(path)
    pos = store.positions()[0]
    assert pos["initial_stop"] == 0.9 and pos["risk_usdt"] == pytest.approx(1.0)
    assert store.state()["cash"] == 500 and store.state()["enabled"] == 1
    assert store.sell("ADAUSDT", 1.1, "test")[0] > 0


def test_new_bots_fire_on_their_setups():
    up = breakout_candles()
    f = brain.features(up)
    i = len(up) - 1
    conv = brain.strategy_convictions(f, i)
    assert set(conv) == set(brain.STRATEGIES)
    assert all(0 <= v <= 1 for v in conv.values())
    # A weak market raises the bar: the same candle no longer clears the threshold.
    weights = {s: 1.0 for s in brain.STRATEGIES}
    strict = brain.evaluate(up, weights, dict(brain.DEFAULT_PARAMS), threshold_boost=5.0)
    assert strict["signal"] == "WAIT"


def test_suspended_bot_has_no_vote(tmp_path):
    engine = _engine(tmp_path)
    with engine.store.connect() as db:
        db.execute("UPDATE strategy_stats SET n=20, sum_r=-40 WHERE name='breakout'")
    assert "breakout" in engine.store.suspended()
    assert engine.store.weights()["breakout"] == 0.0
    result = brain.evaluate(breakout_candles(), engine.store.weights(), dict(brain.DEFAULT_PARAMS))
    assert "breakout" not in result["strategies"]


def test_risk_manager_vetoes_pumped_coin_and_ceo_logs_buys(tmp_path):
    engine = _engine(tmp_path)
    btc = make_candles(drift=0.0005, seed=9, start=60000)
    engine.changes_24h = {"AAAUSDT": 55.0}
    engine._process({"BTCUSDT": btc, "AAAUSDT": breakout_candles()}, [], time.time())
    assert engine.store.positions() == []
    assert engine.decisions[0]["by"] == "RİSK MÜDÜRÜ" and engine.decisions[0]["action"] == "VETO"
    engine.changes_24h = {}
    engine._process({"BTCUSDT": btc, "AAAUSDT": breakout_candles()}, [], time.time())
    assert engine.decisions[0]["by"] == "GENEL MÜDÜR" and engine.decisions[0]["action"] == "BUY"
    org = engine.organization()
    assert len(org["managers"]) == 5 and org["decisions"]


def test_single_weak_bot_is_not_enough():
    up = breakout_candles()
    only_breakout = {s: (1.0 if s == "breakout" else 0.0) for s in brain.STRATEGIES}
    result = brain.evaluate(up, only_breakout, {**brain.DEFAULT_PARAMS, "threshold": 0.5})
    assert set(result["strategies"]) == {"breakout"}
    if result["score"] < 0.5 * brain.SOLO_FACTOR:
        assert result["signal"] == "WAIT" and result["reason"].startswith("solo:")
    assert brain.confirmed(2, 1.0, 0.9) and not brain.confirmed(1, 1.0, 0.9)
    assert brain.confirmed(1, 1.2, 0.9)


def test_interval_change_restarts_learning_but_keeps_wallet(tmp_path):
    path = str(tmp_path / "paper.sqlite3")
    store = Store(path)
    with store.connect() as db:
        db.execute("UPDATE strategy_stats SET n=7 WHERE name='trend'")
        db.execute("UPDATE state SET cash=777, interval='5m'")
    store = Store(path)
    assert store.strategy_stats()["trend"]["n"] == 0
    assert store.state()["cash"] == 777 and store.state()["interval"] == "15m"


def test_performance_manager_benches_a_realistically_losing_bot(tmp_path):
    # 20 trades at -0.5R each: v1.7's weight rule (<= 0.35) never benched this bot.
    engine = _engine(tmp_path)
    with engine.store.connect() as db:
        db.execute("UPDATE strategy_stats SET n=20, sum_r=-10 WHERE name='trend'")
        db.execute("UPDATE strategy_stats SET n=20, sum_r=4 WHERE name='breakout'")
        db.execute("UPDATE strategy_stats SET n=5, sum_r=-5 WHERE name='squeeze'")
    benched = engine.store.suspended()
    assert "trend" in benched
    assert "breakout" not in benched
    assert "squeeze" not in benched     # not enough evidence yet


def test_risk_off_regime_needs_a_stronger_setup():
    weights = {s: 1.0 for s in brain.STRATEGIES}
    normal = brain.evaluate(breakout_candles(), weights, dict(brain.DEFAULT_PARAMS))
    assert normal["signal"] == "BUY"
    off = brain.evaluate(breakout_candles(), weights, dict(brain.DEFAULT_PARAMS), regime="risk_off")
    assert off["threshold"] == round(normal["threshold"] + brain.RISK_OFF_EXTRA, 3)
    assert (off["signal"] == "BUY") == brain.confirmed(len(off["strategies"]), off["score"], off["threshold"])
    weak = brain.evaluate(breakout_candles(), {s: 0.4 for s in brain.STRATEGIES}, dict(brain.DEFAULT_PARAMS),
                          regime="risk_off")
    assert weak["signal"] == "WAIT"


def test_coin_lagging_btc_is_skipped():
    weights = {s: 1.0 for s in brain.STRATEGIES}
    up = breakout_candles()
    f = brain.features(up)
    coin_roc = f["roc36"][-1]
    lagging = brain.evaluate(up, weights, dict(brain.DEFAULT_PARAMS), btc_roc36=coin_roc + 0.01)
    assert lagging["signal"] == "WAIT" and lagging["reason"] == "weak_vs_btc"
    leading = brain.evaluate(up, weights, dict(brain.DEFAULT_PARAMS), btc_roc36=coin_roc - 0.01)
    assert leading["signal"] == "BUY"


def test_thin_pairs_are_dropped_from_the_universe():
    import asyncio
    from app.paper import top_volume_symbols

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return [
                {"symbol": "AAAUSDT", "lastPrice": "1", "quoteVolume": "9000000", "priceChangePercent": "1", "count": 120000},
                {"symbol": "THINUSDT", "lastPrice": "60", "quoteVolume": "8000000", "priceChangePercent": "1", "count": 300},
            ]

    class Client:
        async def get(self, url):
            return Resp()

    ranked = asyncio.run(top_volume_symbols(Client()))
    assert [r["symbol"] for r in ranked] == ["AAAUSDT"]

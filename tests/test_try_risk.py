from decimal import Decimal

from app.try_risk import make_plan, RESERVE_TRY, TOTAL_CAP, DAILY_LOSS_LIMIT


BUY = {
    "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
    "threshold": 0.9, "price_try": 2500000, "atr_try": 1000,
    "min_notional_try": "10",
}


def test_plan_caps_budget_and_keeps_reserve():
    plan = make_plan([BUY], "150", "100")
    assert plan["status"] == "proposal"
    assert Decimal(plan["proposed_order_try"]) == Decimal("18.00")   # 90 TL / 5 coins
    assert Decimal(plan["reserve_try"]) == RESERVE_TRY
    assert Decimal(plan["max_total_budget_try"]) == TOTAL_CAP
    assert Decimal(plan["planned_max_loss_try"]) <= Decimal("1.00")
    assert plan["execution_enabled"] is False


def test_no_buy_signal_or_missing_atr_never_proposes():
    assert make_plan([{"symbol": "BTC_TRY", "signal": "WAIT"}], "100", "100")["status"] == "no_valid_signal"
    missing_atr = {k: v for k, v in BUY.items() if k != "atr_try"}
    assert make_plan([missing_atr], "100", "100")["status"] == "no_valid_signal"


def test_exchange_minimum_and_balance_are_respected():
    too_high_minimum = {**BUY, "min_notional_try": "95"}
    assert make_plan([too_high_minimum], "100", "100")["status"] == "blocked_minimum_or_risk"
    assert make_plan([BUY], "5", "100")["status"] == "blocked_minimum_or_risk"


def test_bad_wallet_values_are_fail_closed():
    plan = make_plan([BUY], "NaN", "Infinity")
    assert plan["status"] == "blocked_minimum_or_risk"
    assert plan["execution_enabled"] is False


def test_daily_loss_trade_count_and_open_position_gates():
    loss = make_plan([BUY], "100", "100", {"daily_loss_try": str(DAILY_LOSS_LIMIT)})
    trades = make_plan([BUY], "100", "100", {"trades_today": 10})
    position = make_plan([BUY], "100", "100", {"open_positions": 5})
    assert make_plan([BUY], "100", "100", {"open_positions": 4})["status"] == "proposal"
    assert make_plan([BUY], "100", "100", exclude={"BTC_TRY"})["status"] == "no_valid_signal"
    assert make_plan([BUY], "25", "100")["status"] == "proposal"          # 15 TL left after the reserve
    assert make_plan([BUY], "19", "100")["status"] == "blocked_minimum_or_risk"   # reserve stays
    assert loss["status"] == "blocked_daily_loss"
    assert trades["status"] == "blocked_daily_trade_limit"
    assert position["status"] == "blocked_open_position"


def test_invalid_stop_price_blocks_plan():
    invalid = {**BUY, "price_try": 100, "atr_try": 100}
    assert make_plan([invalid], "100", "100")["status"] == "blocked_invalid_risk_prices"

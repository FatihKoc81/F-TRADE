from decimal import Decimal

from app.try_risk import make_plan, RESERVE_TRY, TOTAL_CAP


def test_plan_keeps_ten_try_reserve_and_caps_at_ninety():
    plan = make_plan([{
        "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
        "threshold": 0.9, "price_try": 2500000, "atr_try": 1000,
        "min_notional_try": "10"
    }], "150", "100")
    assert plan["status"] == "proposal"
    assert Decimal(plan["proposed_order_try"]) == Decimal("90.00")
    assert Decimal(plan["reserve_try"]) == RESERVE_TRY
    assert Decimal(plan["max_total_budget_try"]) == TOTAL_CAP
    assert Decimal(plan["stop_loss_try"]) == Decimal("2497800.0")
    assert Decimal(plan["take_profit_try"]) == Decimal("2504400.0")
    assert plan["execution_enabled"] is False


def test_plan_does_not_propose_when_no_buy_signal():
    plan = make_plan([{"symbol": "BTC_TRY", "signal": "WAIT"}], "100", "100")
    assert plan["status"] == "no_valid_signal"
    assert plan["execution_enabled"] is False


def test_plan_blocks_when_exchange_minimum_cannot_be_met():
    plan = make_plan([{
        "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
        "threshold": 0.9, "price_try": 2500000, "atr_try": 1000,
        "min_notional_try": "95"
    }], "100", "100")
    assert plan["status"] == "blocked_minimum_or_balance"
    assert plan["proposed_order_try"] == "0.00"


def test_plan_rejects_bad_or_nonfinite_wallet_values():
    plan = make_plan([{
        "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
        "threshold": 0.9, "price_try": 2500000, "atr_try": 1000,
        "min_notional_try": "10"
    }], "NaN", "Infinity")
    assert plan["status"] == "blocked_minimum_or_balance"
    assert plan["execution_enabled"] is False


def test_plan_rejects_missing_atr_and_invalid_stop():
    missing = make_plan([{
        "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
        "threshold": 0.9, "price_try": 2500000,
        "min_notional_try": "10"
    }], "100", "100")
    invalid = make_plan([{
        "symbol": "BTC_TRY", "signal": "BUY", "score": 1.2,
        "threshold": 0.9, "price_try": 100, "atr_try": 100,
        "min_notional_try": "10"
    }], "100", "100")
    assert missing["execution_enabled"] is False
    assert invalid["status"] == "blocked_invalid_risk_prices"

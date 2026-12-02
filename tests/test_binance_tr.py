from decimal import Decimal

from app.binance_tr import budget_try, configured, live_enabled


def test_default_budget_is_one_hundred_try(monkeypatch):
    monkeypatch.delenv("BINANCE_TR_BUDGET_TRY", raising=False)
    assert budget_try() == Decimal("100")


def test_budget_cannot_be_configured_above_one_hundred_try(monkeypatch):
    monkeypatch.setenv("BINANCE_TR_BUDGET_TRY", "1000")
    assert budget_try() == Decimal("100")


def test_live_trading_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("BINANCE_TR_LIVE_TRADING", raising=False)
    assert live_enabled() is False


def test_binance_tr_credentials_are_server_side(monkeypatch):
    monkeypatch.delenv("BINANCE_TR_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_TR_API_SECRET", raising=False)
    assert configured() is False

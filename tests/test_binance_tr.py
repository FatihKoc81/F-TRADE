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


def test_kline_sources_fallback_order():
    from app.binance_tr import kline_sources
    srcs = list(kline_sources("BTC_TRY", "15m", 100))
    assert srcs[0][1]["symbol"] == "BTCTRY" and srcs[-1][1]["symbol"] == "BTC_TRY"
    assert "/api/v3/klines" in srcs[0][0] and any("binance.vision" in u for u, _ in srcs)


def test_kline_row_dict_and_list():
    from app.binance_tr import _kline_row
    a = _kline_row([1, "1", "2", "0.5", "1.5", "10", 2])
    b = _kline_row({"openTime": 1, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10", "closeTime": 2})
    assert a == b

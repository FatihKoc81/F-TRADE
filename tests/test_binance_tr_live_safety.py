from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import binance_tr


def test_order_detail_uses_signed_query(monkeypatch):
    seen = {}

    async def fake_request(method, path, params=None, signed=False):
        seen.update(method=method, path=path, params=params, signed=signed)
        return {"status": 2, "executedQty": "1"}

    monkeypatch.setattr(binance_tr, "_request", fake_request)
    import asyncio
    result = asyncio.run(binance_tr.order_detail("12345"))
    assert result["status"] == 2
    assert seen == {
        "method": "GET",
        "path": "/open/v1/orders/detail",
        "params": {"orderId": "12345"},
        "signed": True,
    }


def test_oco_refuses_when_live_trading_disabled(monkeypatch):
    monkeypatch.setattr(binance_tr, "live_enabled", lambda: False)
    import asyncio
    with pytest.raises(HTTPException) as error:
        asyncio.run(binance_tr.oco_sell(
            "BTC_TRY", Decimal("0.001"), Decimal("3000000"),
            Decimal("2800000"), Decimal("2790000")
        ))
    assert error.value.status_code == 423


def test_signed_params_never_enable_withdrawals(monkeypatch):
    monkeypatch.setenv("BINANCE_TR_API_KEY", "test-key")
    monkeypatch.setenv("BINANCE_TR_API_SECRET", "test-secret")
    values, headers = binance_tr._signed_params({"symbol": "BTC_TRY"})
    assert "signature" in values
    assert headers == {"X-MBX-APIKEY": "test-key"}
    assert "withdraw" not in values
    assert "transfer" not in values

import pytest
from fastapi import HTTPException

from app.binance_account import account_snapshot, credentials_configured


def test_binance_credentials_are_not_configured_by_default(monkeypatch):
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_API_SECRET", raising=False)
    assert credentials_configured() is False


@pytest.mark.asyncio
async def test_account_endpoint_requires_server_side_credentials(monkeypatch):
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_API_SECRET", raising=False)
    with pytest.raises(HTTPException) as exc:
        await account_snapshot()
    assert exc.value.status_code == 503

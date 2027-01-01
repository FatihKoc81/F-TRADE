"""Regression tests for independent local/offline operation. No real exchange calls."""
import asyncio
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app import auto_trader, binance_tr, main

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_enable_flags_cannot_reenable_real_money(monkeypatch):
    monkeypatch.setenv("BINANCE_TR_LIVE_TRADING", "true")
    monkeypatch.setenv("BINANCE_TR_AUTO", "true")
    assert not binance_tr.live_enabled()
    assert not auto_trader.enabled()
    async def idle():
        await asyncio.Event().wait()
    monkeypatch.setattr(main, "auto_loop", idle)
    monkeypatch.delenv("FTRADE_PAPER_LOOP", raising=False)
    with TestClient(main.app, raise_server_exceptions=True) as client:
        # Lifespan must not start the former remote live loop.
        health = client.get("/health").json()
        assert health["status"] == "ok"
        assert health["live_trading_enabled"] is False
        assert health["automatic_execution"] is False
        status = client.get("/trader/auto/status").json()
        assert status["enabled"] is False
        assert status["running"] is False
        assert status["live_trading_enabled"] is False
        assert client.get("/trader/config").json()["live_trading_enabled"] is False
        assert client.get("/paper/status").status_code == 200


@pytest.mark.asyncio
async def test_lifespan_starts_only_local_engine(monkeypatch):
    started = asyncio.Event()

    async def fake_paper():
        started.set()
        await asyncio.Event().wait()

    async def forbidden_live(*args):
        raise AssertionError("real-money background task must not run")

    monkeypatch.delenv("FTRADE_PAPER_LOOP", raising=False)
    monkeypatch.setattr(main, "auto_loop", fake_paper)
    monkeypatch.setattr(auto_trader, "loop", forbidden_live)
    monkeypatch.setenv("BINANCE_TR_LIVE_TRADING", "true")
    monkeypatch.setenv("BINANCE_TR_AUTO", "true")
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), timeout=1)
        assert auto_trader.enabled() is False


@pytest.mark.asyncio
async def test_order_request_is_blocked_without_any_exchange_access(monkeypatch):
    monkeypatch.setenv("BINANCE_TR_LIVE_TRADING", "true")
    monkeypatch.setenv("BINANCE_TR_AUTO", "true")
    async def forbidden(*args, **kwargs):
        raise AssertionError("exchange guard must stop before network")
    monkeypatch.setattr(binance_tr, "symbols", forbidden)
    monkeypatch.setattr(binance_tr, "account", forbidden)
    monkeypatch.setattr(binance_tr, "_request", forbidden)
    for operation in (
        binance_tr.market_buy("ABC_TRY", Decimal("20")),
        binance_tr.market_sell("ABC_TRY", Decimal("1")),
        binance_tr.oco_sell("ABC_TRY", Decimal("1"), Decimal("30"), Decimal("20"), Decimal("19")),
    ):
        with pytest.raises(HTTPException) as error:
            await operation
        assert error.value.status_code == 423


def test_hosted_provider_absent_from_runtime_and_configs():
    # Build the prohibited patterns instead of leaving them in the shipped code.
    provider = "ren" + "der"
    prohibited = (("on" + provider + ".com").lower(), (provider + "_external_url").lower(),
                  ("api." + provider + ".com").lower())
    assert not (ROOT / (provider + ".yaml")).exists()
    for path in list((ROOT / "app").glob("*.py")) + list((ROOT / "app/src").rglob("*.kt")) + list((ROOT / ".github/workflows").glob("*.yml")) + [ROOT / ".env.example", ROOT / "README.md"]:
        content = path.read_text().lower()
        assert not any(token in content for token in prohibited), path


def test_android_actions_and_agent_refresh_are_loopback_only():
    p = ROOT / "app/src/main/java/com/ftrade/app/MainActivity.kt"
    text = p.read_text()
    assert 'private const val API = "http://127.0.0.1:8000"' in text
    assert "URL(API + path)" in text
    assert "instanceFollowRedirects = false" in text
    assert "private const val LIVE_API" not in text
    assert "refreshLive(" not in text
    assert 'if (ui.online) runCatching { api("/agents/status") }' in text
    assert 'if (ui.online) runCatching { api("/learning/status") }' in text
    assert "CANLI HESAP DEVRE DIŞI" in text
    assert "Güncel bakiye bilinmiyor" in text
    assert "if (!ui.online) { ui.actionError" in text
    assert "api(path, \"POST\")" in text

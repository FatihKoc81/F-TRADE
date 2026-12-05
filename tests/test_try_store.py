from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app import try_store


def test_snapshot_starts_empty_and_persists(tmp_path, monkeypatch):
    db = tmp_path / "risk.sqlite3"
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(db))
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert try_store.snapshot(now)["trades_today"] == 0
    saved = try_store.record_closed_trade("trade-1", "-0.75", now)
    assert saved["trades_today"] == 1
    assert Decimal(saved["daily_loss_try"]) == Decimal("0.75")
    assert try_store.snapshot(now)["trades_today"] == 1


def test_closed_trade_recording_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "risk.sqlite3"))
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert try_store.record_closed_trade("same-id", "-1", now)["recorded"] is True
    again = try_store.record_closed_trade("same-id", "-1", now)
    assert again["recorded"] is False
    assert again["trades_today"] == 1
    assert Decimal(again["daily_loss_try"]) == Decimal("1")


def test_one_open_position_per_symbol(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "risk.sqlite3"))
    try_store.open_position("p1", "BTC_TRY", "0.00001")
    try_store.open_position("p2", "ETH_TRY", "0.01")
    with pytest.raises(ValueError):
        try_store.open_position("p3", "BTC_TRY", "0.01")
    assert [r["symbol"] for r in try_store.open_position_rows()] == ["BTC_TRY", "ETH_TRY"]
    assert try_store.close_position("p1") is True
    try_store.open_position("p3", "BTC_TRY", "0.01")

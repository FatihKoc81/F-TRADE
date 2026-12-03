import pytest
from app import try_orders


def test_intent_lifecycle_and_restart_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "ledger.sqlite3"))
    try_orders.initialize()
    created = try_orders.create_intent("i-1", "BTC_TRY", "BUY", "ftrade-i-1", "25")
    assert created["status"] == "PREPARED"
    try_orders.transition("i-1", "SUBMITTING")
    try_orders.transition("i-1", "UNKNOWN", error="network timeout")
    try_orders.transition("i-1", "ACKNOWLEDGED", exchange_order_id="123", exchange_status="NEW")
    try_orders.transition("i-1", "PARTIAL", executed_qty="0.0001", quote_qty="10")
    # A new module call reads the same persisted record.
    assert try_orders.get_intent("i-1")["executed_qty"] == "0.0001"
    assert len(try_orders.unresolved()) == 1


def test_invalid_transition_and_duplicate_client_id_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "ledger.sqlite3"))
    try_orders.create_intent("i-1", "BTC_TRY", "BUY", "same-client-id")
    with pytest.raises(ValueError):
        try_orders.transition("i-1", "FILLED")
    with pytest.raises(Exception):
        try_orders.create_intent("i-2", "ETH_TRY", "BUY", "same-client-id")


def test_fill_requires_acknowledged_or_partial_state(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "ledger.sqlite3"))
    try_orders.create_intent("i-1", "BTC_TRY", "BUY", "client-1")
    try_orders.transition("i-1", "SUBMITTING")
    with pytest.raises(ValueError):
        try_orders.transition("i-1", "FILLED")

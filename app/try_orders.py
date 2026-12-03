"""Durable order lifecycle ledger. This module never submits exchange orders."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from app import try_store


ALLOWED = {
    "PREPARED": {"SUBMITTING", "ABORTED"},
    "SUBMITTING": {"UNKNOWN", "ACKNOWLEDGED", "REJECTED"},
    "UNKNOWN": {"ACKNOWLEDGED", "REJECTED", "CANCELED", "RECONCILED"},
    "ACKNOWLEDGED": {"PARTIAL", "FILLED", "CANCELED", "REJECTED"},
    "PARTIAL": {"PARTIAL", "FILLED", "CANCELED"},
    "FILLED": {"PROTECTED", "EXIT_PENDING", "CLOSED"},
    "PROTECTED": {"EXIT_PENDING", "CLOSED"},
    "EXIT_PENDING": {"CLOSED", "PROTECTED"},
    "REJECTED": set(), "CANCELED": set(), "ABORTED": set(),
    "RECONCILED": set(), "CLOSED": set(),
}


def _connect():
    try_store.initialize()
    return try_store._connect()


def initialize():
    with _connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS try_order_intents (
            intent_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL CHECK(side IN ('BUY','SELL','OCO')),
            status TEXT NOT NULL,
            client_order_id TEXT NOT NULL UNIQUE,
            exchange_order_id TEXT,
            order_list_id TEXT,
            requested_qty TEXT,
            executed_qty TEXT NOT NULL DEFAULT '0',
            quote_qty TEXT NOT NULL DEFAULT '0',
            commission_json TEXT NOT NULL DEFAULT '[]',
            last_exchange_status TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_try_order_status ON try_order_intents(status);
        """)
    return {"ok": True, "backend": "sqlite"}


def create_intent(intent_id: str, symbol: str, side: str, client_order_id: str,
                  requested_qty: str | None = None):
    if not all((intent_id, symbol, client_order_id)) or side not in {"BUY", "SELL", "OCO"}:
        raise ValueError("intent_id, symbol, client_order_id and valid side are required")
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            INSERT INTO try_order_intents
            (intent_id,symbol,side,status,client_order_id,requested_qty,created_at,updated_at)
            VALUES(?,?,?,'PREPARED',?,?,?,?)
        """, (intent_id, symbol, side, client_order_id, requested_qty, now, now))
        conn.commit()
    return get_intent(intent_id)


def transition(intent_id: str, new_status: str, *, exchange_order_id=None,
               order_list_id=None, executed_qty=None, quote_qty=None,
               exchange_status=None, commission_json=None, error=None):
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM try_order_intents WHERE intent_id=?", (intent_id,)).fetchone()
        if not row:
            conn.rollback()
            raise KeyError("Unknown order intent")
        old = row["status"]
        if new_status not in ALLOWED.get(old, set()):
            conn.rollback()
            raise ValueError(f"Invalid order transition: {old} -> {new_status}")
        if executed_qty is not None:
            q = Decimal(str(executed_qty))
            if not q.is_finite() or q < 0:
                conn.rollback()
                raise ValueError("executed_qty must be a non-negative finite decimal")
        if quote_qty is not None:
            q = Decimal(str(quote_qty))
            if not q.is_finite() or q < 0:
                conn.rollback()
                raise ValueError("quote_qty must be a non-negative finite decimal")
        conn.execute("""
            UPDATE try_order_intents SET status=?, exchange_order_id=COALESCE(?,exchange_order_id),
            order_list_id=COALESCE(?,order_list_id), executed_qty=COALESCE(?,executed_qty),
            quote_qty=COALESCE(?,quote_qty), last_exchange_status=COALESCE(?,last_exchange_status),
            commission_json=COALESCE(?,commission_json), error=?, updated_at=? WHERE intent_id=?
        """, (new_status, exchange_order_id, order_list_id, executed_qty, quote_qty,
              exchange_status, commission_json, error, now, intent_id))
        conn.commit()
    return get_intent(intent_id)


def get_intent(intent_id: str):
    with _connect() as conn:
        row = conn.execute("SELECT * FROM try_order_intents WHERE intent_id=?", (intent_id,)).fetchone()
        return dict(row) if row else None


def unresolved():
    with _connect() as conn:
        rows = conn.execute("""
            SELECT * FROM try_order_intents
            WHERE status IN ('PREPARED','SUBMITTING','UNKNOWN','ACKNOWLEDGED','PARTIAL','FILLED','EXIT_PENDING')
            ORDER BY created_at
        """).fetchall()
        return [dict(row) for row in rows]

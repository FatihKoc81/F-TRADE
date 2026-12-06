"""Local SQLite ledger for Binance TR TRY risk limits; no exchange orders are sent here."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from decimal import Decimal, InvalidOperation

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "ftrade_try.sqlite3"


def db_path() -> Path:
    raw = os.getenv("FTRADE_TR_DB_PATH", "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_DB


def _connect():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def initialize() -> dict:
    """Create/verify the local ledger. Safe to call on every app startup."""
    with _connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS try_daily_risk (
            day_utc TEXT PRIMARY KEY,
            realized_loss_try TEXT NOT NULL DEFAULT '0',
            trades_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS try_positions (
            position_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            quantity TEXT NOT NULL,
            entry_order_id TEXT,
            status TEXT NOT NULL CHECK(status IN ('OPEN','CLOSED')),
            opened_at TEXT NOT NULL,
            closed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS try_blocked (
            symbol TEXT PRIMARY KEY,
            reason TEXT,
            blocked_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS try_closed_trades (
            trade_id TEXT PRIMARY KEY,
            day_utc TEXT NOT NULL,
            net_pnl_try TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        """)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(try_positions)").fetchall()}
        for col in ("entry", "stop", "target", "try_before"):
            if col not in cols:
                conn.execute(f"ALTER TABLE try_positions ADD COLUMN {col} TEXT")
        conn.execute("SELECT 1").fetchone()
    return {"ok": True, "backend": "sqlite", "path": str(db_path())}


def snapshot(now: datetime | None = None) -> dict:
    initialize()
    day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    with _connect() as conn:
        row = conn.execute(
            "SELECT realized_loss_try, trades_count FROM try_daily_risk WHERE day_utc=?",
            (day,),
        ).fetchone()
        positions = conn.execute(
            "SELECT COUNT(*) AS n FROM try_positions WHERE status='OPEN'"
        ).fetchone()["n"]
    return {
        "day_utc": day,
        "daily_loss_try": row["realized_loss_try"] if row else "0",
        "trades_today": int(row["trades_count"]) if row else 0,
        "open_positions": int(positions),
    }


def record_closed_trade(trade_id: str, net_pnl_try: str,
                        now: datetime | None = None) -> dict:
    """Idempotently record a reconciled, already-closed trade's net P/L."""
    initialize()
    if not trade_id or len(trade_id) > 128:
        raise ValueError("trade_id is required and must be <=128 characters")
    try:
        pnl = Decimal(str(net_pnl_try))
    except (InvalidOperation, ValueError):
        raise ValueError("net_pnl_try must be a finite decimal")
    if not pnl.is_finite():
        raise ValueError("net_pnl_try must be a finite decimal")
    day = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    stamp = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT OR IGNORE INTO try_closed_trades(trade_id,day_utc,net_pnl_try,recorded_at) VALUES(?,?,?,?)",
            (trade_id, day, str(pnl), stamp),
        )
        inserted = cur.rowcount == 1
        if inserted:
            loss = max(Decimal("0"), -pnl)
            current = conn.execute(
                "SELECT realized_loss_try FROM try_daily_risk WHERE day_utc=?", (day,)
            ).fetchone()
            total_loss = (Decimal(current["realized_loss_try"]) if current else Decimal("0")) + loss
            conn.execute("""
                INSERT INTO try_daily_risk(day_utc,realized_loss_try,trades_count)
                VALUES(?,?,1)
                ON CONFLICT(day_utc) DO UPDATE SET
                    realized_loss_try=excluded.realized_loss_try,
                    trades_count=trades_count+1
            """, (day, str(total_loss)))
        conn.commit()
    return {"recorded": inserted, "day_utc": day, **snapshot(now)}


def open_position(position_id: str, symbol: str, quantity: str,
                  entry_order_id: str | None = None, entry: str | None = None,
                  stop: str | None = None, target: str | None = None,
                  try_before: str | None = None) -> dict:
    initialize()
    if not all((position_id, symbol, quantity)):
        raise ValueError("position_id, symbol and quantity are required")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM try_positions WHERE status='OPEN' AND symbol=? LIMIT 1", (symbol,)
        ).fetchone()
        if exists:
            conn.rollback()
            raise ValueError("An open TRY position is already recorded for this symbol")
        conn.execute("""
            INSERT INTO try_positions(position_id,symbol,quantity,entry_order_id,status,opened_at,
                                      entry,stop,target,try_before)
            VALUES(?,?,?,?, 'OPEN', ?,?,?,?,?)
        """, (position_id, symbol, quantity, entry_order_id, datetime.now(timezone.utc).isoformat(),
              entry, stop, target, try_before))
        conn.commit()
    return snapshot()


def close_position(position_id: str) -> bool:
    initialize()
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE try_positions SET status='CLOSED',closed_at=? WHERE position_id=? AND status='OPEN'",
            (datetime.now(timezone.utc).isoformat(), position_id),
        )
        return cur.rowcount == 1


def open_position_row() -> dict | None:
    initialize()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM try_positions WHERE status='OPEN' ORDER BY opened_at LIMIT 1").fetchone()
        return dict(row) if row else None


def open_position_rows() -> list[dict]:
    initialize()
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM try_positions WHERE status='OPEN' ORDER BY opened_at").fetchall()]


def block_symbol(symbol: str, reason: str) -> None:
    """A coin whose sale failed is never bought again (owner 2026-12-06)."""
    initialize()
    with _connect() as conn:
        conn.execute("INSERT OR REPLACE INTO try_blocked(symbol, reason, blocked_at) VALUES (?,?,?)",
                     (symbol, str(reason)[:300], datetime.now(timezone.utc).isoformat(timespec="seconds")))


def blocked_symbols() -> dict:
    initialize()
    with _connect() as conn:
        return {r["symbol"]: r["reason"] for r in conn.execute("SELECT symbol, reason FROM try_blocked")}

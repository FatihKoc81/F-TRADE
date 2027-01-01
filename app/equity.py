"""Account value history for daily / weekly / monthly P&L (owner request 2026-12-05).

The bot stores its total value (TRY + coins at the last price) at most every 15 minutes.
P&L % of a period = (now - first value inside the period) / that value. Periods follow
Turkey time (UTC+3): day from 00:00, week from Monday, month from the 1st. If the history
starts inside a period (fresh server disk), the earliest value is the base (`partial`).
The history is stored locally; the app no longer fetches it from a hosted account service.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app import binance_tr as ex
from app import try_store

TR = timezone(timedelta(hours=3))
EVERY = 900
KEEP_DAYS = 40


def _conn():
    try_store.initialize()
    conn = try_store._connect()
    conn.execute("CREATE TABLE IF NOT EXISTS equity_snapshots (ts INTEGER PRIMARY KEY, equity TEXT NOT NULL)")
    return conn


def record(equity: Decimal, now: float | None = None, force: bool = False) -> bool:
    ts = int(now if now is not None else time.time())
    with _conn() as conn:
        last = conn.execute("SELECT MAX(ts) FROM equity_snapshots").fetchone()[0]
        if not force and last and ts - last < EVERY:
            return False
        conn.execute("INSERT OR REPLACE INTO equity_snapshots VALUES (?, ?)", (ts, str(equity)))
        conn.execute("DELETE FROM equity_snapshots WHERE ts < ?", (ts - KEEP_DAYS * 86400,))
    return True


def history() -> list[tuple[int, float]]:
    with _conn() as conn:
        return [(int(r[0]), float(r[1])) for r in conn.execute("SELECT ts, equity FROM equity_snapshots ORDER BY ts")]


def period_starts(now: float) -> dict[str, float]:
    d = datetime.fromtimestamp(now, TR).replace(hour=0, minute=0, second=0, microsecond=0)
    return {"day": d.timestamp(), "week": (d - timedelta(days=d.weekday())).timestamp(),
            "month": d.replace(day=1).timestamp()}


def periods(points: list[tuple[int, float]], current: float, now: float) -> dict:
    pts = sorted(p for p in points if p[1] > 0)
    out = {}
    for name, start in period_starts(now).items():
        inside = [p for p in pts if p[0] >= start]
        base = inside[0] if inside else (pts[-1] if pts else None)
        if not base:
            out[name] = None
            continue
        pnl = current - base[1]
        out[name] = {"pnl_try": round(pnl, 2), "pct": round(pnl / base[1] * 100, 2),
                     "since": base[0], "partial": bool(pts) and pts[0][0] > start}
    return out


async def holdings() -> list[dict]:
    """Every balance with its last TRY price and value (TRY itself at 1), largest value first."""
    wallet = await ex.account()
    tradable = {m.get("baseAsset"): m.get("symbol") for m in await ex.symbols() if m.get("quoteAsset") == "TRY"}
    out = []
    for b in wallet.get("balances", []):
        qty = Decimal(str(b.get("total", "0")))
        if qty <= 0:
            continue
        price = Decimal("1") if b["asset"] == "TRY" else None
        if price is None and b["asset"] in tradable:
            try:
                price = await ex.last_price(tradable[b["asset"]])
            except Exception:
                price = None
        out.append({"asset": b["asset"], "quantity": str(qty.normalize()), "price_try": str(price) if price else None,
                    "value_try": str((qty * price).quantize(Decimal("0.01"))) if price else None,
                    "locked": str(Decimal(str(b.get("locked", "0"))).normalize())})
    out.sort(key=lambda h: Decimal(h["value_try"] or "0"), reverse=True)
    return out


async def current_equity(items: list[dict] | None = None) -> Decimal:
    """TRY + every coin balance valued at its last TRY price (dust included)."""
    items = items if items is not None else await holdings()
    return sum((Decimal(h["value_try"]) for h in items if h["value_try"]), Decimal("0"))


async def summary(now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    items = await holdings()
    eq = await current_equity(items)
    record(eq, now)
    pts = history()
    return {"equity_try": str(eq.quantize(Decimal("0.01"))), "periods": periods(pts, float(eq), now),
            "holdings": items,
            "snapshots": [[t, round(v, 4)] for t, v in pts]}

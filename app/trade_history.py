"""Real-account trade list: which coin, how much bought at what price, sold at what price, P/L.

Built from Binance TR order history (survives Render disk wipes); buys and sells of one pair
are matched FIFO. Unsold lots are listed as open with the current price.
"""
from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation

from app import binance_tr as ex
from app import try_store

FEE = Decimal("0.001")
_CACHE: dict = {"t": 0.0, "data": None}


def _d(v) -> Decimal:
    try:
        d = Decimal(str(v))
        return d if d.is_finite() else Decimal(0)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(0)


def _fill(o: dict):
    """(side, qty, quote_try, ts_seconds) of a filled order, or None."""
    qty = _d(o.get("executedQty"))
    if qty <= 0:
        return None
    side = o.get("side")
    side = "BUY" if side in (0, "0", "BUY", "buy") else "SELL" if side in (1, "1", "SELL", "sell") else None
    if side is None:
        return None
    quote = _d(o.get("executedQuoteQty") or o.get("executedAmount") or o.get("cummulativeQuoteQty"))
    if quote <= 0:
        quote = qty * _d(o.get("executedPrice") or o.get("avgPrice") or o.get("price"))
    if quote <= 0:
        return None
    ts = _d(o.get("updateTime") or o.get("createTime") or o.get("time"))
    return side, qty, quote, float(ts / 1000 if ts > 10**11 else ts)


def pair(symbol: str, orders: list, price: Decimal | None = None) -> list[dict]:
    """FIFO-match one pair's filled orders into round trips (closed) and open lots."""
    fills = sorted(filter(None, (_fill(o) for o in orders)), key=lambda f: f[3])
    lots: list[list] = []          # [qty_left, unit_price, ts]
    out: list[dict] = []
    coin = symbol.removesuffix("_TRY").removesuffix("TRY")
    for side, qty, quote, ts in fills:
        unit = quote / qty
        if side == "BUY":
            lots.append([qty, unit, ts])
            continue
        left = qty
        while left > 0 and lots:
            lot = lots[0]
            take = min(left, lot[0])
            pnl = take * (unit - lot[1]) - take * (unit + lot[1]) * FEE
            out.append({"symbol": coin, "qty": float(take), "buy_price": float(lot[1]), "sell_price": float(unit),
                        "buy_ts": lot[2], "sell_ts": ts, "pnl_try": float(pnl),
                        "pnl_pct": float((unit - lot[1]) / lot[1] * 100 - FEE * 200), "open": False})
            lot[0] -= take
            left -= take
            if lot[0] <= 0:
                lots.pop(0)
    for qty, unit, ts in lots:
        cur = price if price and price > 0 else None
        out.append({"symbol": coin, "qty": float(qty), "buy_price": float(unit),
                    "sell_price": float(cur) if cur else None, "buy_ts": ts, "sell_ts": None,
                    "pnl_try": float(qty * (cur - unit) - qty * (cur + unit) * FEE) if cur else None,
                    "pnl_pct": float((cur - unit) / unit * 100 - FEE * 200) if cur else None, "open": True})
    return out


def _symbols(held: set) -> set:
    rows = set(held)
    try:
        with try_store._connect() as conn:
            rows |= {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM try_positions")}
    except Exception:
        pass
    return rows


async def trades(limit: int = 50) -> dict:
    if _CACHE["data"] and time.time() - _CACHE["t"] < 60:
        return _CACHE["data"]
    try_store.initialize()
    wallet = await ex.account()
    metas = {m.get("baseAsset"): m.get("symbol") for m in await ex.symbols() if m.get("quoteAsset") == "TRY"}
    held = set()
    for b in wallet.get("balances", []) if isinstance(wallet, dict) else []:
        if b.get("asset") != "TRY" and _d(b.get("total") or (_d(b.get("free")) + _d(b.get("locked")))) > 0 \
                and metas.get(b.get("asset")):
            held.add(metas[b["asset"]])
    rows: list[dict] = []
    errors = []
    for symbol in sorted(_symbols(held)):
        try:
            data = await ex.all_orders(symbol, -1, 200)
            items = data.get("list", data) if isinstance(data, dict) else data
            price = None
            if symbol in held:
                try:
                    price = await ex.last_price(symbol)
                except Exception:
                    pass
            rows += pair(symbol, items or [], price)
        except Exception as exc:
            errors.append(f"{symbol}: {str(getattr(exc, 'detail', exc))[:80]}")
    rows.sort(key=lambda r: r["sell_ts"] or r["buy_ts"] or 0, reverse=True)
    closed = [r for r in rows if not r["open"]]
    data = {"trades": rows[:limit], "closed": len(closed),
            "realized_pnl_try": round(sum(r["pnl_try"] for r in closed), 2),
            "wins": sum(1 for r in closed if r["pnl_try"] > 0), "errors": errors}
    _CACHE.update(t=time.time(), data=data)
    return data

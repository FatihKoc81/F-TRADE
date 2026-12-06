"""Binance TR automatic Spot trader (owner decision 2026-12-03: real money, 100 TL account).

Hard limits (all fail closed):
- runs only when BINANCE_TR_LIVE_TRADING=true AND BINANCE_TR_AUTO=true;
- TRY pairs only, total budget <= 100 TL, 10 TL reserve, up to 5 coins at once (18 TL each), <= 10 entries a day,
  stop for the day after 3 TL realised loss (try_risk / try_store);
- every entry is protected on the exchange by an OCO (take profit + stop-limit), so a restart or a
  Render spin-down never leaves a position unprotected for long; a held coin without an OCO is
  protected (or sold if already below its stop) on the next tick;
- fills are read from balance deltas (exchange truth), never assumed;
- no withdrawals, transfers or non-TRY pairs.
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN

import httpx

from app import binance_tr as ex
from app import equity, try_risk, try_store

TICK_SECONDS = int(os.getenv("BINANCE_TR_AUTO_TICK", "60") or 60)
STOP_LIMIT_GAP = Decimal("0.006")      # stop-limit 0.6 % under the stop trigger so it fills
DUST_TRY = Decimal("10")               # below this a coin balance is dust, not a position
SWEEP_MIN_TRY = Decimal("2")           # dust worth at least this is swept (owner 2026-12-05, BNB 8 TL)
SWEEP_LEFTOVER_TRY = Decimal("0.50")   # a remainder below one lot step worth less than this may stay behind
SWEEP_BUY_TRY = Decimal("10.50")       # Binance TR minimum order is 10 TL (market_buy needs > 10)
MAX_STEP_SHARE = Decimal("0.03")       # one lot step may be worth at most 3 % of the order (BNB step 0.001 ≈ 30 TL)
_SWEPT: set = set()                    # assets tried this process: a failed sweep is not repeated

LOG: deque = deque(maxlen=60)
STATE = {"running": False, "last_tick": None, "last_error": None, "ticks": 0}


def enabled() -> bool:
    return ex.live_enabled() and os.getenv("BINANCE_TR_AUTO", "false").strip().lower() == "true"


def _log(event: str, **data):
    LOG.append({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": event, **data})


def _d(v, default="0") -> Decimal:
    try:
        r = Decimal(str(v))
        return r if r.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


def _filters(meta):
    return {f.get("filterType"): f for f in meta.get("filters", [])}


def _floor(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _balances(wallet):
    out = {}
    for b in wallet.get("balances", []):
        out[b["asset"]] = (_d(b.get("free")), _d(b.get("locked")))
    return out


SCAN_EVERY = int(os.getenv("BINANCE_TR_SCAN_EVERY", "900") or 900)   # 15m candles: one scan per candle
_LAST_SCAN = {"t": 0.0}


async def _price(symbol: str) -> Decimal:
    try:
        return await ex.last_price(symbol)
    except Exception:
        rows = await ex.klines(symbol, "1m", 30)
        return _d(rows[-1]["close"]) if rows else Decimal("0")


def oco_prices(entry: Decimal, stop: Decimal, target: Decimal):
    """Validated exit prices: stop-limit < stop < entry < target."""
    stop_limit = stop * (Decimal("1") - STOP_LIMIT_GAP)
    if not (Decimal("0") < stop_limit < stop < entry < target):
        raise ValueError("OCO fiyat sırası geçersiz")
    return target, stop, stop_limit


def fallback_exit(entry: Decimal, atr: Decimal | None):
    """Exit levels for a coin the bot holds without a plan (e.g. after a restart)."""
    dist = atr * try_risk.STOP_ATR_MULTIPLIER if atr and atr > 0 else entry * Decimal("0.025")
    dist = max(dist, entry * Decimal("0.012"))
    return entry - dist, entry + dist * try_risk.TAKE_PROFIT_R_MULTIPLIER


async def protect(symbol: str, meta: dict, qty: Decimal, entry: Decimal, stop: Decimal, target: Decimal):
    """Put an OCO on a held balance; if the market is already under the stop, sell at market."""
    price = await _price(symbol)
    if price and price <= stop:
        _log("stop_already_hit_sell", symbol=symbol, price=str(price), stop=str(stop))
        return {"sold": await ex.market_sell(symbol, qty)}
    tp, st, sl = oco_prices(entry if entry > stop else price, stop, target)
    if price and tp <= price:   # target already passed: trail it up a little so OCO is valid
        tp = price * Decimal("1.004")
    res = await ex.oco_sell(symbol, qty, tp, st, sl)
    _log("oco_placed", symbol=symbol, qty=str(qty), tp=str(tp), stop=str(st), stop_limit=str(sl))
    return {"oco": res}


def no_buy_symbols() -> set:
    """Coins the bot never buys: those whose sale failed before, plus BINANCE_TR_NO_BUY (comma list)."""
    manual = {x.strip().upper() for x in os.getenv("BINANCE_TR_NO_BUY", "").split(",") if x.strip()}
    manual |= {x if "_" in x else x + "_TRY" for x in manual}
    try:
        return manual | set(try_store.blocked_symbols())
    except Exception:
        return manual


def sell_problem(meta: dict, spend: Decimal, price: Decimal, stop: Decimal) -> str | None:
    """Why a coin bought for `spend` TL could not be sold cleanly, or None (owner 2026-12-06:
    "satışında sorun olan coinleri alma")."""
    if not meta.get("spotTradingEnable", True) or str(meta.get("status", "TRADING")).upper() not in ("TRADING", "1"):
        return "spot işlem kapalı"
    if not meta.get("ocoEnable", False):
        return "OCO yok"
    if price <= 0 or spend <= 0:
        return "fiyat yok"
    fl = _filters(meta)
    lot = fl.get("LOT_SIZE", {})
    step = _d(lot.get("stepSize"))
    mstep = _d((fl.get("MARKET_LOT_SIZE") or {}).get("stepSize"))
    step = max(step, mstep)
    if step > 0 and step * price > spend * MAX_STEP_SHARE:
        return "lot adımı çok büyük (satılamayan artık kalır)"
    qty = _floor(spend * Decimal("0.998") / price, step)
    if qty <= 0 or qty < _d(lot.get("minQty")):
        return "alınan miktar lot minimumunun altında"
    minimum = max(_d((fl.get("NOTIONAL") or fl.get("MIN_NOTIONAL") or {}).get("minNotional")), Decimal("10"))
    if stop > 0 and qty * stop * (Decimal("1") - STOP_LIMIT_GAP) < minimum:
        return "stopta satış tutarı Binance TR minimumunun altında kalır"
    return None


def _block(symbol: str, reason) -> None:
    _log("sell_problem_blocked", symbol=symbol, reason=str(reason)[:200])
    try:
        try_store.block_symbol(symbol, str(reason))
    except Exception:
        pass


def exit_estimate(pos: dict, price: Decimal) -> Decimal:
    """Realised P/L of a position its OCO closed: target or stop-limit, whichever side the price is on,
    minus ~0.2 % fees. Exact account P/L is in equity.py; this only feeds the daily loss limit."""
    qty, entry = _d(pos.get("quantity")), _d(pos.get("entry"))
    stop, target = _d(pos.get("stop")), _d(pos.get("target"))
    if qty <= 0 or entry <= 0:
        return Decimal("0")
    if stop > 0 and target > 0:
        exit_price = target if price >= (stop + target) / 2 else stop * (Decimal("1") - STOP_LIMIT_GAP)
    else:
        exit_price = price or entry
    return qty * (exit_price - entry) - qty * (exit_price + entry) * Decimal("0.001")


async def sweep_dust(bal, by_base, busy) -> dict | None:
    """Unsellable small balance (2-10 TL, below the 10 TL order minimum): buy 10.50 TL of the same coin
    so the total clears the minimum, then sell all of it at market. One asset per tick, once per process."""
    free_try = bal.get("TRY", (Decimal(0), Decimal(0)))[0]
    for asset, (free, locked) in bal.items():
        meta = by_base.get(asset)
        if asset == "TRY" or not meta or asset in _SWEPT or locked > 0 or meta["symbol"] in busy:
            continue
        if not meta.get("spotTradingEnable", True) or free <= 0:
            continue
        price = await _price(meta["symbol"])
        value = free * price
        if not (SWEEP_MIN_TRY <= value < DUST_TRY) or price <= 0:
            continue
        # buy enough that dust + purchase is a whole number of lot steps worth >= the order minimum
        # Binance TR: MARKET_LOT_SIZE may say step 0 while LOT_SIZE still applies (BNB_TRY: 0.001)
        fl = _filters(meta)
        step = _d((fl.get("MARKET_LOT_SIZE") or {}).get("stepSize")) or _d((fl.get("LOT_SIZE") or {}).get("stepSize"))
        lot = fl.get("LOT_SIZE", {})
        if step > 0 and (free % step) * price > SWEEP_LEFTOVER_TRY:
            continue    # most of the dust is below one lot step: no buy can make it sellable (BNB 0.00038 / 0.001)
        min_qty = _d(lot.get("minQty"))
        target = free + max(SWEEP_BUY_TRY / price, min_qty)
        if step > 0:
            target = (target / step).to_integral_value(rounding="ROUND_CEILING") * step + free % step
        spend = max(SWEEP_BUY_TRY, ((target - free) * price * Decimal("1.01")).quantize(Decimal("0.01")))
        if spend > Decimal("30") or free_try < spend + try_risk.RESERVE_TRY:
            continue
        _SWEPT.add(asset)
        _log("dust_sweep_buy", symbol=meta["symbol"], dust_try=str(value.quantize(Decimal("0.01"))),
             spend_try=str(spend))
        await ex.market_buy(meta["symbol"], spend)
        total = free
        for _ in range(6):
            await asyncio.sleep(2)
            total = _balances(await ex.account()).get(asset, (Decimal(0), Decimal(0)))[0]
            if total > free:
                break
        if total <= free:
            _block(meta["symbol"], "toz satışı doğrulanamadı")
            _log("dust_sweep_unconfirmed", symbol=meta["symbol"])
            return {"action": "sweep_unconfirmed", "symbol": meta["symbol"]}
        qty = _floor(total, step)
        try:
            await ex.market_sell(meta["symbol"], qty)
        except Exception as exc:
            _block(meta["symbol"], getattr(exc, "detail", None) or exc)
            raise
        _log("dust_sweep_sold", symbol=meta["symbol"], qty=str(qty),
             value_try=str((qty * price).quantize(Decimal("0.01"))))
        return {"action": "sweep", "symbol": meta["symbol"], "qty": str(qty)}
    return None


async def tick(scan_fn):
    """One decision step. scan_fn() -> the /trader/scan payload."""
    symbols = await ex.symbols()
    by_symbol = {m.get("symbol"): m for m in symbols if m.get("quoteAsset") == "TRY"}
    by_base = {m.get("baseAsset"): m for m in by_symbol.values()}
    wallet = await ex.account()
    if not wallet.get("can_trade"):
        _log("account_cannot_trade")
        return {"action": "none", "reason": "can_trade false"}
    bal = _balances(wallet)
    positions = {p["symbol"]: p for p in try_store.open_position_rows()}

    # 1) existing coin holdings -> keep them protected
    held = []
    for asset, (free, locked) in bal.items():
        meta = by_base.get(asset)
        if asset == "TRY" or not meta:
            continue
        total = free + locked
        if total <= 0:
            continue
        lot = _filters(meta).get("LOT_SIZE", {})
        tradable = _floor(total, _d(lot.get("stepSize")))
        if tradable <= 0 or tradable < _d(lot.get("minQty")):
            continue            # below the lot size: dust that can never be sold
        price = await _price(meta["symbol"])
        if tradable * price >= DUST_TRY:
            held.append((asset, meta, free, locked, price))
    held_symbols = {meta["symbol"] for _, meta, *_ in held}

    for symbol, pos in list(positions.items()):
        if symbol in held_symbols:
            continue
        # the OCO (or a stop sell) closed it: book the estimated realised P/L
        price = Decimal("0")
        try:
            price = await _price(symbol)
        except Exception:
            pass
        pnl = exit_estimate(pos, price)
        try_store.record_closed_trade(pos["position_id"], str(pnl))
        try_store.close_position(pos["position_id"])
        _log("position_closed", symbol=symbol, pnl_try=str(pnl.quantize(Decimal("0.01"))))
        del positions[symbol]

    protected = []
    for asset, meta, free, locked, price in held:
        if locked > 0:
            continue            # OCO already working on the exchange
        lot = _filters(meta).get("LOT_SIZE", {})
        qty = _floor(free, _d(lot.get("stepSize")))
        if qty <= 0 or qty * price < DUST_TRY:
            continue
        pos = positions.get(meta["symbol"])
        if pos and pos.get("stop") and pos.get("target"):
            stop, target, entry = _d(pos["stop"]), _d(pos["target"]), _d(pos.get("entry"))
        else:
            stop, target = fallback_exit(price, None)
            entry = price
            if not pos:
                try_store.open_position(uuid.uuid4().hex[:16], meta["symbol"], str(qty), None,
                                        entry=str(price), stop=str(stop), target=str(target))
                positions[meta["symbol"]] = {"symbol": meta["symbol"]}
        try:
            await protect(meta["symbol"], meta, qty, entry, stop, target)
        except Exception as exc:
            _block(meta["symbol"], getattr(exc, "detail", None) or exc)
            raise
        protected.append(meta["symbol"])
    if protected:
        return {"action": "protect", "symbol": protected[0], "symbols": protected}

    swept = await sweep_dust(bal, by_base, held_symbols | set(positions))
    if swept:
        return swept

    open_symbols = held_symbols | set(positions)
    if len(open_symbols) >= try_risk.MAX_OPEN_POSITIONS:
        return {"action": "hold", "symbol": sorted(open_symbols)[0], "symbols": sorted(open_symbols)}

    # 2) a free slot -> look for one new entry (one per 15 min scan)
    free_try = bal.get("TRY", (Decimal(0), Decimal(0)))[0]
    if time.time() - _LAST_SCAN["t"] < SCAN_EVERY:
        return {"action": "hold" if open_symbols else "wait", "symbols": sorted(open_symbols),
                "reason": "sonraki 15 dk mum taraması bekleniyor"}
    _LAST_SCAN["t"] = time.time()
    scan = await scan_fn()
    items = [x for x in scan.get("items", [])
             if by_symbol.get(x.get("symbol"), {}).get("ocoEnable", False)]
    risk = {**try_store.snapshot(), "open_positions": len(open_symbols)}
    skip = set(open_symbols) | no_buy_symbols()
    skipped = []
    for _ in range(8):
        plan = try_risk.make_plan(items, free_try, ex.budget_try(), risk_state=risk, exclude=skip)
        if plan.get("status") != "proposal":
            break
        problem = sell_problem(by_symbol[plan["symbol"]], _d(plan["proposed_order_try"]),
                               _d(plan.get("price_try")), _d(plan.get("stop_loss_try")))
        if not problem:
            break
        _log("skip_unsellable", symbol=plan["symbol"], reason=problem)
        skip.add(plan["symbol"])
        skipped.append(f"{plan['symbol']} alınmadı: {problem}")
    if plan.get("status") != "proposal" and skipped:
        plan = {**plan, "reason": "; ".join(skipped)}
    if plan.get("status") != "proposal":
        return {"action": "hold" if open_symbols else "wait", "symbols": sorted(open_symbols), "reason": plan.get("reason"), "regime": scan.get("market_regime")}
    symbol = plan["symbol"]
    meta = by_symbol[symbol]
    base = meta["baseAsset"]
    spend = _d(plan["proposed_order_try"])
    base_before = sum(bal.get(base, (Decimal(0), Decimal(0))))
    _log("buy", symbol=symbol, spend_try=str(spend), score=plan.get("score"),
         stop=plan.get("stop_loss_try"), target=plan.get("take_profit_try"))
    order = await ex.market_buy(symbol, spend)
    got = Decimal("0")
    for _ in range(6):                      # wait for the fill to show in the balance
        await asyncio.sleep(2)
        after = _balances(await ex.account())
        got = sum(after.get(base, (Decimal(0), Decimal(0)))) - base_before
        if got > 0:
            break
    if got <= 0:
        _log("buy_unconfirmed", symbol=symbol, order=str(order)[:200])
        return {"action": "buy_unconfirmed", "symbol": symbol}
    entry = spend / got
    try_store.open_position(uuid.uuid4().hex[:16], symbol, str(got), str((order or {}).get("orderId", "")),
                            entry=str(entry), stop=plan["stop_loss_try"], target=plan["take_profit_try"])
    _log("bought", symbol=symbol, qty=str(got), entry=str(entry))
    lot = _filters(meta).get("LOT_SIZE", {})
    qty = _floor(got, _d(lot.get("stepSize")))
    try:
        await protect(symbol, meta, qty, entry, _d(plan["stop_loss_try"]), _d(plan["take_profit_try"]))
    except Exception as exc:
        _block(symbol, getattr(exc, "detail", None) or exc)
        raise
    return {"action": "bought", "symbol": symbol, "qty": str(got)}


async def _keepalive():
    url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if not url:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            await c.get(url + "/health")
    except Exception:
        pass


async def loop(scan_fn):
    """Background task started with the app; idles unless enabled()."""
    last_ping = 0.0
    last_equity = 0.0
    while True:
        try:
            if enabled():
                STATE["running"] = True
                if time.time() - last_ping > 240:   # Render free tier sleeps after 15 min without traffic
                    last_ping = time.time()
                    await _keepalive()
                res = await tick(scan_fn)
                STATE["ticks"] += 1
                STATE["last_tick"] = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), **res}
                STATE["last_error"] = None
                if time.time() - last_equity > equity.EVERY:
                    last_equity = time.time()
                    try:
                        equity.record(await equity.current_equity())
                    except Exception:
                        pass
            else:
                STATE["running"] = False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            STATE["last_error"] = str(detail)[:300]
            _log("error", detail=str(detail)[:300])
        await asyncio.sleep(TICK_SECONDS)


def status():
    return {"enabled": enabled(), "live_trading_enabled": ex.live_enabled(), **STATE,
            "risk": try_store.snapshot(), "position": try_store.open_position_row(),
            "positions": try_store.open_position_rows(), "no_buy": sorted(no_buy_symbols()),
            "max_open_positions": try_risk.MAX_OPEN_POSITIONS,
            "log": list(LOG)[-25:]}

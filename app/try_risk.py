"""Conservative, non-executing Binance TR Spot trade planner.

This module creates a bounded proposal only. It never submits exchange orders.
Daily limits are descriptive until a durable position/trade ledger is connected.
"""
from decimal import Decimal, InvalidOperation

TOTAL_CAP = Decimal("100.00")
RESERVE_TRY = Decimal("10.00")
MAX_OPEN_POSITIONS = 1
STOP_ATR_MULTIPLIER = Decimal("2.2")
TAKE_PROFIT_R_MULTIPLIER = Decimal("2.0")


def _dec(value, default=Decimal("0")):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def make_plan(scan_items, free_try, budget_try):
    """Return a dry-run proposal with ATR-derived stop/target; never place an order."""
    budget = min(max(_dec(budget_try), Decimal("0")), TOTAL_CAP)
    available = min(max(_dec(free_try), Decimal("0")), budget)
    deployable = max(Decimal("0"), min(available, budget - RESERVE_TRY))
    candidates = [
        item for item in (scan_items or [])
        if item.get("signal") == "BUY"
        and _dec(item.get("price_try")) > 0
        and _dec(item.get("atr_try")) > 0
        and _dec(item.get("score")) >= _dec(item.get("threshold"))
    ]
    candidates.sort(key=lambda item: _dec(item.get("score")), reverse=True)
    if not candidates:
        return {
            "mode": "dry_run", "status": "no_valid_signal", "proposed_order_try": "0.00",
            "reserve_try": str(RESERVE_TRY),
            "reason": "BUY sinyali yok veya ATR/fiyat verisi geçersiz.",
            "execution_enabled": False,
        }

    candidate = candidates[0]
    minimum = _dec(candidate.get("min_notional_try"))
    proposed = deployable.quantize(Decimal("0.01"))
    if proposed <= minimum or proposed <= 0:
        return {
            "mode": "dry_run", "status": "blocked_minimum_or_balance",
            "symbol": candidate.get("symbol"), "proposed_order_try": "0.00",
            "minimum_notional_try": str(minimum), "available_try": str(available),
            "reserve_try": str(RESERVE_TRY),
            "reason": "Bakiye, 10 TL rezerv ve parite minimumu birlikte karşılanmıyor.",
            "execution_enabled": False,
        }

    price = _dec(candidate["price_try"])
    atr = _dec(candidate["atr_try"])
    stop_distance = atr * STOP_ATR_MULTIPLIER
    stop = price - stop_distance
    target = price + stop_distance * TAKE_PROFIT_R_MULTIPLIER
    if stop <= 0 or target <= price:
        return {
            "mode": "dry_run", "status": "blocked_invalid_risk_prices",
            "symbol": candidate.get("symbol"), "proposed_order_try": "0.00",
            "reason": "ATR tabanlı stop/hedef fiyatı geçersiz.",
            "execution_enabled": False,
        }

    return {
        "mode": "dry_run", "status": "proposal",
        "symbol": candidate.get("symbol"), "signal": "BUY",
        "score": candidate.get("score"), "threshold": candidate.get("threshold"),
        "price_try": str(price), "atr_try": str(atr),
        "proposed_order_try": str(proposed),
        "max_total_budget_try": str(TOTAL_CAP),
        "reserve_try": str(RESERVE_TRY),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "stop_loss_try": str(stop),
        "take_profit_try": str(target),
        "stop_atr_multiplier": str(STOP_ATR_MULTIPLIER),
        "take_profit_r_multiplier": str(TAKE_PROFIT_R_MULTIPLIER),
        "reason": "Yalnızca deneme planı; emir gönderilmedi, pozisyon açılmadı.",
        "execution_enabled": False,
    }

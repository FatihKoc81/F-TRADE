"""Conservative, non-executing TRY Spot trade planner.

This module deliberately creates proposals only. It never submits exchange orders.
"""
from decimal import Decimal, InvalidOperation

TOTAL_CAP = Decimal("100.00")
RESERVE_TRY = Decimal("10.00")
DAILY_LOSS_LIMIT = Decimal("3.00")
MAX_DAILY_TRADES = 3
MAX_OPEN_POSITIONS = 1


def _dec(value, default=Decimal("0")):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def make_plan(scan_items, free_try, budget_try):
    """Return one bounded proposal; never an order instruction to the exchange."""
    budget = min(_dec(budget_try), TOTAL_CAP)
    available = min(_dec(free_try), budget)
    deployable = max(Decimal("0"), min(available, budget - RESERVE_TRY))
    candidates = [
        item for item in (scan_items or [])
        if item.get("signal") == "BUY"
        and _dec(item.get("price_try")) > 0
        and _dec(item.get("score")) >= _dec(item.get("threshold"))
    ]
    candidates.sort(key=lambda item: _dec(item.get("score")), reverse=True)
    if not candidates:
        return {
            "mode": "dry_run", "status": "no_signal", "proposed_order_try": "0.00",
            "reserve_try": str(RESERVE_TRY), "reason": "Risk eşiğini geçen BUY sinyali yok.",
            "execution_enabled": False,
        }
    candidate = candidates[0]
    minimum = _dec(candidate.get("min_notional_try"))
    # Leave room for taker fees and price movement; do not size below venue minimum.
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
    return {
        "mode": "dry_run", "status": "proposal",
        "symbol": candidate.get("symbol"), "signal": "BUY",
        "score": candidate.get("score"), "threshold": candidate.get("threshold"),
        "price_try": candidate.get("price_try"),
        "proposed_order_try": str(proposed),
        "max_total_budget_try": str(TOTAL_CAP),
        "reserve_try": str(RESERVE_TRY),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "daily_loss_limit_try": str(DAILY_LOSS_LIMIT),
        "max_daily_trades": MAX_DAILY_TRADES,
        "reason": "Yalnızca deneme planı; emir gönderilmedi.",
        "execution_enabled": False,
    }

"""Fail-closed TRY Spot risk planner. This module never submits exchange orders."""
from decimal import Decimal, InvalidOperation

TOTAL_CAP = Decimal("100.00")
RESERVE_TRY = Decimal("10.00")
DAILY_LOSS_LIMIT = Decimal("3.00")
MAX_DAILY_TRADES = 10
MAX_OPEN_POSITIONS = 5          # owner 2026-12-05: up to 5 coins at once
SLOT_TRY = (TOTAL_CAP - RESERVE_TRY) / MAX_OPEN_POSITIONS   # 18 TL per coin
MAX_RISK_PER_TRADE = Decimal("1.00")
STOP_ATR_MULTIPLIER = Decimal("2.2")
TAKE_PROFIT_R_MULTIPLIER = Decimal("2.0")
ROUND_TRIP_COST_BUFFER = Decimal("0.010")  # 1% combined fee/slippage allowance


def _dec(value, default=Decimal("0")):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, TypeError, ValueError):
        return default


def make_plan(scan_items, free_try, budget_try, risk_state=None, exclude=()):
    """Create one proposal. State is caller-supplied; absent durable state means no execution."""
    state = risk_state or {}
    budget = min(max(_dec(budget_try), Decimal("0")), TOTAL_CAP)
    available = min(max(_dec(free_try), Decimal("0")), budget)
    slot = max(Decimal("0"), (budget - RESERVE_TRY) / MAX_OPEN_POSITIONS)
    # each coin gets one slot; the 10 TL reserve always stays as free TRY
    deployable = max(Decimal("0"), min(available - RESERVE_TRY, slot))
    daily_loss_used = max(Decimal("0"), _dec(state.get("daily_loss_try")))
    trades_today = max(0, int(_dec(state.get("trades_today"))))
    open_positions = max(0, int(_dec(state.get("open_positions"))))

    def blocked(status, reason, **extra):
        return {
            "mode": "dry_run", "status": status, "proposed_order_try": "0.00",
            "reserve_try": str(RESERVE_TRY), "execution_enabled": False,
            "daily_loss_limit_try": str(DAILY_LOSS_LIMIT),
            "daily_loss_used_try": str(daily_loss_used),
            "max_daily_trades": MAX_DAILY_TRADES, "trades_today": trades_today,
            "max_open_positions": MAX_OPEN_POSITIONS, "open_positions": open_positions,
            "reason": reason, **extra,
        }

    if daily_loss_used >= DAILY_LOSS_LIMIT:
        return blocked("blocked_daily_loss", "Günlük 3 TL zarar sınırına ulaşıldı.")
    if trades_today >= MAX_DAILY_TRADES:
        return blocked("blocked_daily_trade_limit", "Günlük işlem sayısı sınırına ulaşıldı.")
    if open_positions >= MAX_OPEN_POSITIONS:
        return blocked("blocked_open_position", f"Aynı anda en fazla {MAX_OPEN_POSITIONS} coin açık olabilir.")
    candidates = [
        item for item in (scan_items or [])
        if item.get("symbol") not in set(exclude)
        if item.get("signal") == "BUY"
        and _dec(item.get("price_try")) > 0
        and _dec(item.get("atr_try")) > 0
        and _dec(item.get("score")) >= _dec(item.get("threshold"))
    ]
    candidates.sort(key=lambda item: _dec(item.get("score")), reverse=True)
    if not candidates:
        return blocked("no_valid_signal", "BUY sinyali yok veya ATR/fiyat verisi geçersiz.")

    candidate = candidates[0]
    minimum = _dec(candidate.get("min_notional_try"))
    price = _dec(candidate["price_try"])
    atr = _dec(candidate["atr_try"])
    stop_distance = atr * STOP_ATR_MULTIPLIER
    stop = price - stop_distance
    target = price + stop_distance * TAKE_PROFIT_R_MULTIPLIER
    if stop <= 0 or target <= price:
        return blocked("blocked_invalid_risk_prices", "ATR tabanlı stop/hedef fiyatı geçersiz.",
                       symbol=candidate.get("symbol"))

    stop_pct = stop_distance / price
    # Size by the lesser of the coin's slot (18 TL) and 1 TL planned loss.
    risk_sized = MAX_RISK_PER_TRADE / (stop_pct + ROUND_TRIP_COST_BUFFER)
    proposed = min(deployable, risk_sized).quantize(Decimal("0.01"))
    if proposed <= minimum or proposed <= 0:
        return blocked("blocked_minimum_or_risk", "Parite minimumu, rezerv ve 1 TL risk sınırı birlikte karşılanmıyor.",
                       symbol=candidate.get("symbol"), minimum_notional_try=str(minimum),
                       risk_sized_order_try=str(proposed))

    return {
        "mode": "dry_run", "status": "proposal",
        "symbol": candidate.get("symbol"), "signal": "BUY",
        "score": candidate.get("score"), "threshold": candidate.get("threshold"),
        "price_try": str(price), "atr_try": str(atr),
        "proposed_order_try": str(proposed),
        "max_total_budget_try": str(TOTAL_CAP),
        "reserve_try": str(RESERVE_TRY),
        "max_open_positions": MAX_OPEN_POSITIONS,
        "stop_loss_try": str(stop), "take_profit_try": str(target),
        "planned_max_loss_try": str((proposed * (stop_pct + ROUND_TRIP_COST_BUFFER)).quantize(Decimal("0.01"))),
        "daily_loss_limit_try": str(DAILY_LOSS_LIMIT),
        "daily_loss_used_try": str(daily_loss_used),
        "max_daily_trades": MAX_DAILY_TRADES, "trades_today": trades_today,
        "open_positions": open_positions,
        "round_trip_cost_buffer_pct": str(ROUND_TRIP_COST_BUFFER * 100),
        "reason": "Deneme planı; günlük durum kalıcı depodan doğrulanmadı ve emir gönderilmedi.",
        "execution_enabled": False,
    }

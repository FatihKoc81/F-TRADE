import asyncio
import time
from dataclasses import dataclass, field

import httpx

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
FEE_RATE = 0.001
SLIPPAGE = 0.0005
START_BALANCE = 1000.0


@dataclass
class Position:
    symbol: str
    quantity: float
    entry_price: float
    opened_at: float = field(default_factory=time.time)


class PaperEngine:
    """In-memory paper engine. It never sends exchange orders."""
    def __init__(self):
        self.cash = START_BALANCE
        self.positions: dict[str, Position] = {}
        self.trades: list[dict] = []
        self.enabled = False
        self.last_cycle = None
        self.last_error = None
        self._lock = asyncio.Lock()

    async def market_candles(self, client: httpx.AsyncClient, symbol: str):
        response = await client.get(
            "https://api.binance.com/api/v3/klines",
            params={"symbol": symbol, "interval": "5m", "limit": 60},
        )
        response.raise_for_status()
        return [float(row[4]) for row in response.json()]

    @staticmethod
    def indicators(closes: list[float]) -> tuple[float, float, float]:
        def ema(values, period):
            alpha = 2 / (period + 1)
            result = values[0]
            for value in values[1:]:
                result = alpha * value + (1 - alpha) * result
            return result

        changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(change, 0) for change in changes[-14:]]
        losses = [max(-change, 0) for change in changes[-14:]]
        avg_gain = sum(gains) / 14
        avg_loss = sum(losses) / 14
        rsi = 100.0 if avg_loss == 0 else 100 - (100 / (1 + avg_gain / avg_loss))
        return ema(closes[-30:], 9), ema(closes[-30:], 21), rsi

    async def cycle(self):
        async with self._lock:
            async with httpx.AsyncClient(timeout=12) as client:
                for symbol in SYMBOLS:
                    closes = await self.market_candles(client, symbol)
                    if len(closes) < 30:
                        continue
                    price = closes[-1]
                    fast, slow, rsi = self.indicators(closes)
                    position = self.positions.get(symbol)

                    if position:
                        change = (price - position.entry_price) / position.entry_price
                        exit_signal = fast < slow or rsi >= 72 or change <= -0.02 or change >= 0.03
                        if exit_signal:
                            execution = price * (1 - SLIPPAGE)
                            proceeds = position.quantity * execution * (1 - FEE_RATE)
                            self.cash += proceeds
                            pnl = proceeds - (position.quantity * position.entry_price)
                            self.trades.append({
                                "symbol": symbol, "side": "SELL",
                                "price": execution, "quantity": position.quantity,
                                "pnl_usdt": round(pnl, 4), "time": time.time(),
                                "reason": "strategy_or_risk_exit"
                            })
                            del self.positions[symbol]
                    elif fast > slow and 50 <= rsi <= 68 and len(self.positions) < 3:
                        allocation = min(self.cash * 0.10, self.cash)
                        if allocation >= 10:
                            execution = price * (1 + SLIPPAGE)
                            quantity = (allocation * (1 - FEE_RATE)) / execution
                            self.cash -= allocation
                            self.positions[symbol] = Position(symbol, quantity, execution)
                            self.trades.append({
                                "symbol": symbol, "side": "BUY",
                                "price": execution, "quantity": quantity,
                                "pnl_usdt": 0.0, "time": time.time(),
                                "reason": "ema9_above_ema21_rsi_50_68"
                            })
            self.last_cycle = time.time()
            self.last_error = None

    def status(self):
        return {
            "mode": "paper-only",
            "auto_enabled": self.enabled,
            "initial_balance_usdt": START_BALANCE,
            "cash_usdt": round(self.cash, 4),
            "positions": [
                {"symbol": p.symbol, "quantity": p.quantity, "entry_price": p.entry_price}
                for p in self.positions.values()
            ],
            "recent_trades": self.trades[-30:],
            "last_cycle": self.last_cycle,
            "last_error": self.last_error,
            "strategy": {
                "name": "balanced",
                "entry": "EMA9 > EMA21 and RSI 50-68",
                "exit": "EMA9 < EMA21 or RSI >= 72 or stop -2% or take profit +3%",
                "max_positions": 3,
                "allocation_per_trade": "10% of available cash",
            },
            "live_trading_enabled": False,
        }


engine = PaperEngine()


async def auto_loop():
    while True:
        if engine.enabled:
            try:
                await engine.cycle()
            except Exception as exc:
                engine.last_error = str(exc)[:300]
        await asyncio.sleep(60)

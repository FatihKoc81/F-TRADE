import asyncio
import json
import os
import sqlite3
import time
from datetime import datetime, timezone

import httpx

# Fallback pairs are used only if Binance's 24h ranking endpoint is unavailable.
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
EXCLUDED_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USDS"}

async def top_volume_symbols(client, limit=100):
    response = await client.get("https://api.binance.com/api/v3/ticker/24hr")
    response.raise_for_status()
    ranked = []
    for row in response.json():
        symbol = str(row.get("symbol", ""))
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        if base in EXCLUDED_BASES or base.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        try:
            price = float(row.get("lastPrice", 0))
            volume = float(row.get("quoteVolume", 0))
        except (TypeError, ValueError):
            continue
        if price > 0 and volume > 0:
            ranked.append({"symbol": symbol, "price": price, "quote_volume_usdt": volume})
    ranked.sort(key=lambda item: item["quote_volume_usdt"], reverse=True)
    return ranked[:limit]
INTERVAL = "5m"
START_BALANCE = 1000.0
FEE_RATE = 0.001
SLIPPAGE = 0.0005
MAX_POSITIONS = 5
MIN_BUY_SCORE = 2  # Temporary relaxed paper-trading threshold
RISK_FRACTION = 0.005
MAX_ALLOC_FRACTION = 0.10
MAX_DAILY_LOSS = 0.03
MAX_DRAWDOWN = 0.08
STOP_ATR = 2.2
TAKE_PROFIT_R = 2.0
DB_PATH = os.getenv("PAPER_DB_PATH", "ftrade_paper.sqlite3")


class Store:
    def __init__(self, path=DB_PATH):
        self.path = path
        self._init()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def _init(self):
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS state (
                id INTEGER PRIMARY KEY CHECK(id=1), cash REAL NOT NULL,
                enabled INTEGER NOT NULL, peak_equity REAL NOT NULL,
                day_key TEXT NOT NULL, day_start_equity REAL NOT NULL,
                last_cycle REAL, last_error TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS positions (
                symbol TEXT PRIMARY KEY, qty REAL NOT NULL, entry REAL NOT NULL,
                stop REAL NOT NULL, target REAL NOT NULL, opened REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL,
                fee REAL NOT NULL, pnl REAL NOT NULL, reason TEXT NOT NULL,
                ts REAL NOT NULL)""")
            row = db.execute("SELECT id FROM state WHERE id=1").fetchone()
            if row is None:
                db.execute("INSERT INTO state VALUES(1, ?, 0, ?, ?, ?, NULL, NULL)",
                           (START_BALANCE, START_BALANCE,
                            datetime.now(timezone.utc).date().isoformat(), START_BALANCE))

    def state(self):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM state WHERE id=1").fetchone())

    def set_enabled(self, enabled):
        with self.connect() as db:
            db.execute("UPDATE state SET enabled=? WHERE id=1", (int(enabled),))

    def set_error(self, error):
        with self.connect() as db:
            db.execute("UPDATE state SET last_error=? WHERE id=1", (str(error)[:300],))

    def snapshot(self, cash, enabled, peak, day_key, day_equity, last_cycle, error):
        with self.connect() as db:
            db.execute("""UPDATE state SET cash=?, enabled=?, peak_equity=?,
                day_key=?, day_start_equity=?, last_cycle=?, last_error=? WHERE id=1""",
                (cash, int(enabled), peak, day_key, day_equity, last_cycle, error))

    def positions(self):
        with self.connect() as db:
            return [dict(x) for x in db.execute("SELECT * FROM positions ORDER BY symbol")]

    def position(self, symbol):
        with self.connect() as db:
            row = db.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
            return dict(row) if row else None

    def trades(self, limit=50):
        with self.connect() as db:
            return [dict(x) for x in db.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))]

    def buy(self, symbol, qty, price, fee, stop, target, reason):
        now = time.time()
        with self.connect() as db:
            state = db.execute("SELECT cash FROM state WHERE id=1").fetchone()
            cost = qty * price + fee
            if state["cash"] + 1e-8 < cost:
                return False
            db.execute("UPDATE state SET cash=cash-? WHERE id=1", (cost,))
            db.execute("INSERT INTO positions VALUES(?,?,?,?,?,?)",
                       (symbol, qty, price, stop, target, now))
            db.execute("""INSERT INTO trades(symbol,side,qty,price,fee,pnl,reason,ts)
                VALUES(?,?,?,?,?,?,?,?)""",
                (symbol, "BUY", qty, price, fee, 0.0, reason, now))
            return True

    def sell(self, symbol, price, reason):
        now = time.time()
        with self.connect() as db:
            pos = db.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
            if pos is None:
                return None
            gross = pos["qty"] * price
            fee = gross * FEE_RATE
            net = gross - fee
            entry_cost = pos["qty"] * pos["entry"] * (1 + FEE_RATE)
            pnl = net - entry_cost
            db.execute("UPDATE state SET cash=cash+? WHERE id=1", (net,))
            db.execute("DELETE FROM positions WHERE symbol=?", (symbol,))
            db.execute("""INSERT INTO trades(symbol,side,qty,price,fee,pnl,reason,ts)
                VALUES(?,?,?,?,?,?,?,?)""",
                (symbol, "SELL", pos["qty"], price, fee, pnl, reason, now))
            return pnl


def ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    for x in values[period:]:
        value = alpha * x + (1 - alpha) * value
    return value


def rsi(values, period=14):
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    if len(changes) < period:
        return None
    gains = [max(x, 0) for x in changes[-period:]]
    losses = [max(-x, 0) for x in changes[-period:]]
    up, down = sum(gains) / period, sum(losses) / period
    if down == 0:
        return 100.0
    return 100 - 100 / (1 + up / down)


def atr(candles, period=14):
    trs = []
    for i in range(1, len(candles)):
        high, low = candles[i][2], candles[i][3]
        prev = candles[i-1][4]
        trs.append(max(high-low, abs(high-prev), abs(low-prev)))
    return sum(trs[-period:]) / min(period, len(trs)) if trs else 0.0


def macd_hist(values):
    if len(values) < 35:
        return None
    return (ema(values, 12) - ema(values, 26)) - ema(
        [ema(values[:i+1], 12) - ema(values[:i+1], 26)
         for i in range(25, len(values))], 9)


def analyze(candles):
    closes = [c[4] for c in candles]
    volumes = [c[5] for c in candles]
    if len(closes) < 80:
        return {"signal": "WAIT", "score": 0, "reason": "insufficient_history"}
    fast, slow = ema(closes[-100:], 20), ema(closes[-100:], 50)
    trend_fast, trend_slow = ema(closes[-220:], 50), ema(closes[-220:], 200)
    strength = rsi(closes, 14)
    volatility = atr(candles, 14)
    mh = macd_hist(closes[-100:])
    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = volumes[-1] / avg_volume if avg_volume else 0
    price = closes[-1]
    atr_pct = volatility / price if price else 0
    score = 0
    reasons = []
    if fast and slow and fast > slow:
        score += 2; reasons.append("short_trend_up")
    if trend_fast and trend_slow and trend_fast > trend_slow:
        score += 2; reasons.append("long_trend_up")
    if mh is not None and mh > 0:
        score += 1; reasons.append("macd_positive")
    if strength is not None and 48 <= strength <= 67:
        score += 1; reasons.append("rsi_momentum")
    if volume_ratio >= 1.15:
        score += 1; reasons.append("volume_confirmation")
    if atr_pct > 0.035 or atr_pct < 0.001:
        return {"signal": "WAIT", "score": score, "reason": "volatility_filter",
                "price": price, "atr": volatility, "rsi": strength,
                "volume_ratio": volume_ratio}
    if trend_fast and trend_slow and trend_fast < trend_slow:
        return {"signal": "WAIT", "score": score, "reason": "bear_market_filter",
                "price": price, "atr": volatility, "rsi": strength,
                "volume_ratio": volume_ratio}
    signal = "BUY" if score >= MIN_BUY_SCORE else "WAIT"
    return {"signal": signal, "score": score, "reason": ",".join(reasons),
            "price": price, "atr": volatility, "rsi": strength,
            "volume_ratio": volume_ratio, "ema20": fast, "ema50": slow,
            "trend_50": trend_fast, "trend_200": trend_slow}


class PaperEngine:
    """Conservative, persistent paper-trading engine. No exchange order endpoints."""
    def __init__(self):
        self.store = Store()
        self.lock = asyncio.Lock()
        self.last_analysis = {}
        self.last_scan_failures = []

    async def candles_limited(self, client, symbol, semaphore):
        async with semaphore:
            return await self.candles(client, symbol)

    async def candles(self, client, symbol):
        response = await client.get("https://api.binance.com/api/v3/klines",
            params={"symbol": symbol, "interval": INTERVAL, "limit": 250})
        response.raise_for_status()
        raw = response.json()
        # Ignore the currently-forming candle to avoid look-ahead/repainting.
        rows = raw[:-1]
        return [[int(x[0]), float(x[1]), float(x[2]), float(x[3]),
                 float(x[4]), float(x[5]), int(x[6])] for x in rows]

    async def cycle(self):
        async with self.lock:
            state = self.store.state()
            cash, peak = state["cash"], state["peak_equity"]
            today = datetime.now(timezone.utc).date().isoformat()
            day_key = state["day_key"]
            day_start = state["day_start_equity"]
            if today != day_key:
                day_key, day_start = today, peak
            positions = {p["symbol"]: p for p in self.store.positions()}
            market = {}
            failures = []
            async with httpx.AsyncClient(timeout=25) as client:
                try:
                    ranked = await top_volume_symbols(client, 100)
                    symbols = [item["symbol"] for item in ranked] or list(SYMBOLS)
                except Exception as exc:
                    failures.append(f"24h volume ranking: {str(exc)[:100]}")
                    symbols = list(SYMBOLS)
                semaphore = asyncio.Semaphore(12)
                fetched = await asyncio.gather(
                    *(self.candles_limited(client, symbol, semaphore) for symbol in symbols),
                    return_exceptions=True
                )
            for symbol, rows in zip(symbols, fetched):
                if isinstance(rows, Exception):
                    failures.append(f"{symbol}: {str(rows)[:100]}")
                elif rows:
                    market[symbol] = rows
            if not market:
                raise RuntimeError("Binance mum verisi alınamadı: " + "; ".join(failures))
            analyses = {s: analyze(rows) for s, rows in market.items()}
            self.last_analysis = analyses
            self.last_scan_failures = failures
            marks = {s: rows[-1][4] for s, rows in market.items() if rows}
            equity = cash + sum(p["qty"] * marks.get(s, p["entry"])
                                for s, p in positions.items())
            peak = max(peak, equity)
            daily_loss = (day_start - equity) / day_start if day_start else 0
            drawdown = (peak - equity) / peak if peak else 0
            halted = daily_loss >= MAX_DAILY_LOSS or drawdown >= MAX_DRAWDOWN

            for symbol, pos in list(positions.items()):
                price = marks.get(symbol)
                if price is None:
                    continue
                reason = None
                if price <= pos["stop"]:
                    reason = "stop_loss"
                elif price >= pos["target"]:
                    reason = "take_profit"
                else:
                    analysis = analyses.get(symbol, {})
                    if analysis.get("signal") == "WAIT" and analysis.get("reason") == "bear_market_filter":
                        reason = "trend_exit"
                if reason:
                    execution = price * (1 - SLIPPAGE)
                    self.store.sell(symbol, execution, reason)

            state = self.store.state()
            cash = state["cash"]
            positions = {p["symbol"]: p for p in self.store.positions()}
            if not halted and len(positions) < MAX_POSITIONS:
                for symbol, rows in market.items():
                    if symbol in positions or len(positions) >= MAX_POSITIONS:
                        continue
                    a = analyses.get(symbol, {})
                    if a.get("signal") != "BUY":
                        continue
                    price, vol = a["price"], a["atr"]
                    stop_distance = max(vol * STOP_ATR, price * 0.008)
                    risk_budget = equity * RISK_FRACTION
                    qty_by_risk = risk_budget / stop_distance
                    qty_by_cap = (cash * MAX_ALLOC_FRACTION) / (price * (1 + FEE_RATE))
                    qty = min(qty_by_risk, qty_by_cap)
                    if qty <= 0:
                        continue
                    execution = price * (1 + SLIPPAGE)
                    fee = qty * execution * FEE_RATE
                    stop_price = execution - stop_distance
                    target_price = execution + stop_distance * TAKE_PROFIT_R
                    if self.store.buy(symbol, qty, execution, fee, stop_price,
                                      target_price, a["reason"]):
                        cash = self.store.state()["cash"]
                        positions[symbol] = self.store.position(symbol)

            state = self.store.state()
            self.store.snapshot(state["cash"], state["enabled"], peak, day_key,
                day_start, time.time(), None)

    def status(self):
        state = self.store.state()
        positions = self.store.positions()
        trades = self.store.trades()
        return {
            "mode": "paper-only", "auto_enabled": bool(state["enabled"]),
            "initial_balance_usdt": START_BALANCE, "cash_usdt": round(state["cash"], 4),
            "positions": positions, "recent_trades": trades,
            "last_cycle": state["last_cycle"], "last_error": state["last_error"],
            "risk": {"risk_per_trade": RISK_FRACTION, "max_daily_loss": MAX_DAILY_LOSS,
                     "max_drawdown": MAX_DRAWDOWN, "max_positions": MAX_POSITIONS, "minimum_buy_score": MIN_BUY_SCORE, "temporary_relaxed_entry": True},
            "scan_universe": 100, "scan_interval_seconds": 60,
            "strategy": {"name": "balanced_multi_factor",
                "features": ["EMA20/50", "EMA50/200 market regime", "MACD",
                    "RSI14", "ATR14 volatility filter", "volume confirmation"],
                "stop": "2.2 x ATR", "take_profit": "2R",
                "position_sizing": "0.5% equity risk, max 10% cash allocation"},
            "live_trading_enabled": False
        }


engine = PaperEngine()


async def auto_loop():
    while True:
        state = engine.store.state()
        if state["enabled"]:
            try:
                await engine.cycle()
            except Exception as exc:
                engine.store.set_error(exc)
        await asyncio.sleep(60)

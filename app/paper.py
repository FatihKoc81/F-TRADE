"""Persistent, self-improving paper-trading engine. No exchange order endpoints exist here."""
import asyncio
import json
from collections import deque
import os
import sqlite3
import time
from datetime import datetime, timezone

import httpx

from app import brain
from app.dex import DexRadar
from app.brain import FEE_RATE, SLIPPAGE, STRATEGIES

# Fallback pairs are used only if Binance's 24h ranking endpoint is unavailable.
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
EXCLUDED_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USDS", "EUR",
                  "AEUR", "EURI", "XUSD", "USD1", "BFUSD", "PAXG"}
BINANCE = "https://api.binance.com"
INTERVAL = "15m"
BAR_MS = 15 * 60 * 1000
START_BALANCE = 1000.0
MAX_POSITIONS = 5
RISK_FRACTION = 0.006         # equity risked per trade at full confidence
MAX_ALLOC_FRACTION = 0.20     # max share of equity in one position
MIN_NOTIONAL = 5.0
MAX_DAILY_LOSS = 0.03
MAX_DRAWDOWN = 0.10
DRAWDOWN_COOLDOWN = 6 * 3600
LOSS_COOLDOWN = 4 * 3600      # no re-entry into a symbol for 4h after a losing exit (less churn)
OPTIMIZE_EVERY = 6 * 3600
MAX_EXPOSURE = 0.85           # Risk Müdürü: at most 85% of equity invested
MAX_PUMP_24H = 30.0           # Risk Müdürü: do not chase coins up more than 30% in 24h
SUSPEND_MIN_TRADES = 10       # Performans Müdürü: bots need evidence before suspension
SUSPEND_EXPECTANCY = -0.15    # ... and are benched while their shrunk expectancy is below -0.15R.
# (v1.7 benched at weight <= 0.35, i.e. about -0.9R per trade after shrinkage: with a -1R stop
# that was unreachable, so no bot was ever benched.)
MIN_TRADES_24H = 5000         # skip thin pairs (few trades in 24h) even inside the top 100
MAX_CEX_SLIPPAGE = 0.005      # Risk Müdürü: order-book fill must cost less than 0.5%
KILL_FRACTION = 0.5           # hard stop: equity at half of the start disables the engine
OPTIMIZER_SYMBOLS = 20
SCAN_INTERVAL = 60
DB_PATH = os.getenv("PAPER_DB_PATH", "ftrade_paper.sqlite3")

# Back-compat for callers that imported these from paper.py.
MIN_BUY_SCORE = brain.DEFAULT_PARAMS["threshold"]
STOP_ATR = brain.DEFAULT_PARAMS["stop_atr"]
TAKE_PROFIT_R = brain.DEFAULT_PARAMS["tp_r"]


async def top_volume_symbols(client, limit=100):
    response = await client.get(f"{BINANCE}/api/v3/ticker/24hr")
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
            change = float(row.get("priceChangePercent", 0))
            count = int(row.get("count", MIN_TRADES_24H))
        except (TypeError, ValueError):
            continue
        if count < MIN_TRADES_24H:
            continue
        if price > 0 and volume > 0:
            ranked.append({"symbol": symbol, "price": price, "quote_volume_usdt": volume,
                           "change_24h_pct": change})
    ranked.sort(key=lambda item: item["quote_volume_usdt"], reverse=True)
    return ranked[:limit]


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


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
            db.execute("""CREATE TABLE IF NOT EXISTS strategy_stats (
                name TEXT PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0,
                wins INTEGER NOT NULL DEFAULT 0, sum_r REAL NOT NULL DEFAULT 0,
                gross_win_r REAL NOT NULL DEFAULT 0, gross_loss_r REAL NOT NULL DEFAULT 0,
                bt_n INTEGER NOT NULL DEFAULT 0, bt_sum_r REAL NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS params (
                key TEXT PRIMARY KEY, value REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS optimizer_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
                adopted INTEGER NOT NULL, params TEXT NOT NULL, report TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS equity (
                ts REAL PRIMARY KEY, equity REAL NOT NULL, cash REAL NOT NULL)""")
            # Migrations for databases created by v1.4.x.
            for name, ddl in (("risk_mult", "REAL NOT NULL DEFAULT 1.0"),
                              ("halted_until", "REAL NOT NULL DEFAULT 0"),
                              ("halt_reason", "TEXT"), ("last_optimize", "REAL NOT NULL DEFAULT 0"),
                              ("regime", "TEXT"), ("interval", "TEXT")):
                if name not in _columns(db, "state"):
                    db.execute(f"ALTER TABLE state ADD COLUMN {name} {ddl}")
            for name, ddl in (("strategies", "TEXT NOT NULL DEFAULT 'legacy'"),
                              ("risk_usdt", "REAL NOT NULL DEFAULT 0"),
                              ("initial_stop", "REAL NOT NULL DEFAULT 0"),
                              ("highest", "REAL NOT NULL DEFAULT 0"),
                              ("last_bar", "INTEGER NOT NULL DEFAULT 0"),
                              ("score", "REAL NOT NULL DEFAULT 0")):
                if name not in _columns(db, "positions"):
                    db.execute(f"ALTER TABLE positions ADD COLUMN {name} {ddl}")
            for name, ddl in (("r_multiple", "REAL NOT NULL DEFAULT 0"),
                              ("strategies", "TEXT NOT NULL DEFAULT ''")):
                if name not in _columns(db, "trades"):
                    db.execute(f"ALTER TABLE trades ADD COLUMN {name} {ddl}")
            db.execute("""UPDATE positions SET initial_stop=stop, highest=entry,
                risk_usdt=qty*MAX(entry-stop, 0), last_bar=CAST(opened*1000 AS INTEGER)
                WHERE initial_stop=0""")
            if db.execute("SELECT id FROM state WHERE id=1").fetchone() is None:
                db.execute("""INSERT INTO state(id, cash, enabled, peak_equity, day_key,
                    day_start_equity, last_cycle, last_error) VALUES(1, ?, 0, ?, ?, ?, NULL, NULL)""",
                    (START_BALANCE, START_BALANCE,
                     datetime.now(timezone.utc).date().isoformat(), START_BALANCE))
            # Statistics learned on another candle interval do not transfer: start learning
            # afresh (wallet, positions and trade history are kept).
            old = db.execute("SELECT interval FROM state WHERE id=1").fetchone()[0]
            if old != INTERVAL:
                db.execute("DELETE FROM strategy_stats")
                db.execute("DELETE FROM params")
                db.execute("UPDATE state SET interval=?, last_optimize=0 WHERE id=1", (INTERVAL,))
            for name in STRATEGIES:
                db.execute("INSERT OR IGNORE INTO strategy_stats(name) VALUES(?)", (name,))
            for key, value in brain.DEFAULT_PARAMS.items():
                db.execute("INSERT OR IGNORE INTO params VALUES(?, ?)", (key, value))

    # ---- state
    def state(self):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM state WHERE id=1").fetchone())

    def update_state(self, **fields):
        if not fields:
            return
        names = ", ".join(f"{k}=?" for k in fields)
        with self.connect() as db:
            db.execute(f"UPDATE state SET {names} WHERE id=1", tuple(fields.values()))

    def set_enabled(self, enabled):
        self.update_state(enabled=int(enabled))

    def set_error(self, error):
        self.update_state(last_error=str(error)[:300])

    # ---- learning
    def params(self):
        with self.connect() as db:
            return {row["key"]: row["value"] for row in db.execute("SELECT * FROM params")}

    def set_params(self, params):
        with self.connect() as db:
            for key, value in params.items():
                db.execute("INSERT OR REPLACE INTO params VALUES(?, ?)", (key, float(value)))

    def strategy_stats(self):
        with self.connect() as db:
            return {row["name"]: dict(row) for row in db.execute("SELECT * FROM strategy_stats")}

    def raw_weights(self):
        return {name: brain.strategy_weight(s["n"], s["sum_r"], s["bt_n"], s["bt_sum_r"])
                for name, s in self.strategy_stats().items() if name in STRATEGIES}

    def suspended(self):
        """Performans Müdürü: bots with enough evidence and a poor record are benched.

        Their weight still includes backtest results, so a bot whose backtests improve
        climbs back above the bar and is reinstated automatically."""
        return {name for name, s in self.strategy_stats().items()
                if name in STRATEGIES and s["n"] >= SUSPEND_MIN_TRADES
                and brain.shrunk_expectancy(s["n"], s["sum_r"], s["bt_n"], s["bt_sum_r"]) < SUSPEND_EXPECTANCY}

    def weights(self):
        benched = self.suspended()
        return {name: (0.0 if name in benched else w) for name, w in self.raw_weights().items()}

    def set_backtest_stats(self, per_strategy):
        with self.connect() as db:
            for name, row in per_strategy.items():
                db.execute("UPDATE strategy_stats SET bt_n=?, bt_sum_r=? WHERE name=?",
                           (row["trades"], row["sum_r"], name))

    def record_optimizer(self, report):
        with self.connect() as db:
            db.execute("INSERT INTO optimizer_runs(ts, adopted, params, report) VALUES(?,?,?,?)",
                       (time.time(), int(report.get("adopted", False)),
                        json.dumps(report.get("params", {})), json.dumps(report)))
            db.execute("UPDATE state SET last_optimize=? WHERE id=1", (time.time(),))

    def optimizer_runs(self, limit=10):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM optimizer_runs ORDER BY id DESC LIMIT ?", (limit,))
            out = []
            for row in rows:
                item = dict(row)
                item["report"] = json.loads(item["report"])
                item["params"] = json.loads(item["params"])
                out.append(item)
            return out

    def generation(self):
        with self.connect() as db:
            return db.execute("SELECT COUNT(*) FROM optimizer_runs WHERE adopted=1").fetchone()[0]

    # ---- equity curve
    def record_equity(self, equity, cash):
        now = time.time()
        with self.connect() as db:
            last = db.execute("SELECT MAX(ts) FROM equity").fetchone()[0]
            if last is None or now - last >= 290:
                db.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?)", (now, equity, cash))
                db.execute("DELETE FROM equity WHERE ts < ?", (now - 14 * 86400,))

    def equity_curve(self, limit=288):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM equity ORDER BY ts DESC LIMIT ?", (limit,))
            return [dict(x) for x in rows][::-1]

    # ---- positions & trades
    def positions(self):
        with self.connect() as db:
            return [dict(x) for x in db.execute("SELECT * FROM positions ORDER BY opened")]

    def position(self, symbol):
        with self.connect() as db:
            row = db.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
            return dict(row) if row else None

    def update_position(self, symbol, stop, highest, last_bar):
        with self.connect() as db:
            db.execute("UPDATE positions SET stop=?, highest=?, last_bar=? WHERE symbol=?",
                       (stop, highest, last_bar, symbol))

    def trades(self, limit=50):
        with self.connect() as db:
            return [dict(x) for x in db.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))]

    def trade_totals(self):
        with self.connect() as db:
            row = db.execute("""SELECT COUNT(*) AS n,
                COALESCE(SUM(CASE WHEN side='SELL' THEN pnl END), 0) AS realized,
                COALESCE(SUM(CASE WHEN side='SELL' THEN 1 END), 0) AS closed,
                COALESCE(SUM(CASE WHEN side='SELL' AND pnl > 0 THEN 1 END), 0) AS wins,
                COALESCE(SUM(CASE WHEN side='BUY' THEN qty*price END), 0) AS bought,
                COALESCE(SUM(fee), 0) AS fees FROM trades""").fetchone()
            return dict(row)

    def last_loss_exit(self, symbol):
        with self.connect() as db:
            row = db.execute("""SELECT MAX(ts) FROM trades WHERE symbol=? AND side='SELL'
                AND pnl < 0""", (symbol,)).fetchone()
            return row[0] or 0

    def buy(self, symbol, qty, price, fee, stop, target, reason, strategies="", risk_usdt=0.0,
            last_bar=0, score=0.0):
        now = time.time()
        with self.connect() as db:
            state = db.execute("SELECT cash FROM state WHERE id=1").fetchone()
            cost = qty * price + fee
            if state["cash"] + 1e-8 < cost:
                return False
            if db.execute("SELECT 1 FROM positions WHERE symbol=?", (symbol,)).fetchone():
                return False
            db.execute("UPDATE state SET cash=cash-? WHERE id=1", (cost,))
            db.execute("""INSERT INTO positions(symbol, qty, entry, stop, target, opened,
                strategies, risk_usdt, initial_stop, highest, last_bar, score)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (symbol, qty, price, stop, target, now, strategies, risk_usdt, stop, price,
                 int(last_bar or now * 1000), score))
            db.execute("""INSERT INTO trades(symbol,side,qty,price,fee,pnl,reason,ts,strategies)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (symbol, "BUY", qty, price, fee, 0.0, reason, now, strategies))
            return True

    def sell(self, symbol, price, reason):
        """Close a position at an already slippage-adjusted price. Returns (pnl, r) or None."""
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
            risk = pos["risk_usdt"] or pos["qty"] * max(pos["entry"] - pos["initial_stop"], 0)
            r_multiple = pnl / risk if risk > 0 else 0.0
            db.execute("UPDATE state SET cash=cash+? WHERE id=1", (net,))
            db.execute("DELETE FROM positions WHERE symbol=?", (symbol,))
            db.execute("""INSERT INTO trades(symbol,side,qty,price,fee,pnl,reason,ts,r_multiple,
                strategies) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (symbol, "SELL", pos["qty"], price, fee, pnl, reason, now, r_multiple,
                 pos["strategies"]))
            # Learner: every strategy that voted for this entry is credited with the outcome.
            for name in [s for s in (pos["strategies"] or "").split(",") if s in STRATEGIES]:
                db.execute("""UPDATE strategy_stats SET n=n+1, wins=wins+?, sum_r=sum_r+?,
                    gross_win_r=gross_win_r+?, gross_loss_r=gross_loss_r+? WHERE name=?""",
                    (int(pnl > 0), r_multiple, max(r_multiple, 0), max(-r_multiple, 0), name))
            state = db.execute("SELECT risk_mult FROM state WHERE id=1").fetchone()
            db.execute("UPDATE state SET risk_mult=? WHERE id=1",
                       (brain.next_risk_multiplier(state["risk_mult"], pnl > 0),))
            return pnl, r_multiple

    def reset_account(self):
        """Fresh 1,000 USDT wallet. Learned strategy statistics and parameters are kept."""
        today = datetime.now(timezone.utc).date().isoformat()
        with self.connect() as db:
            db.execute("DELETE FROM positions")
            db.execute("DELETE FROM trades")
            db.execute("DELETE FROM equity")
            db.execute("""UPDATE state SET cash=?, peak_equity=?, day_key=?, day_start_equity=?,
                risk_mult=1.0, halted_until=0, halt_reason=NULL, last_error=NULL WHERE id=1""",
                (START_BALANCE, START_BALANCE, today, START_BALANCE))


class PaperEngine:
    """Self-improving paper-trading engine. No exchange order endpoints."""

    def __init__(self, store=None):
        self.store = store or Store()
        self.lock = asyncio.Lock()
        self.optimizing = False
        self.last_analysis = {}
        self.last_scan_failures = []
        self.marks = {}
        self.regime = "neutral"
        self.optimizer_task = None
        self.changes_24h = {}
        self.breadth = None
        self.mood = "neutral"
        self.decisions = deque(maxlen=80)
        self.spreads = {}
        self._skip_seen = deque(maxlen=400)
        self.last_votes = {}
        self.dex = DexRadar(self.store.path, self.decide)

    def _log_skips(self, analyses, now):
        """Every near-miss gets a logged reason (once per candle), not just the trades."""
        near = []
        for symbol, a in analyses.items():
            reason = a.get("reason", "")
            if a.get("signal") == "BUY" or not a.get("strategies"):
                continue
            if reason.startswith(("solo:", "weak:")) and a["score"] >= 0.7 * a["threshold"] or reason == "fee_filter":
                near.append((a["score"], symbol, a))
        for _, symbol, a in sorted(near, reverse=True)[:3]:
            key = (symbol, a.get("close_time"))
            if key in self._skip_seen:
                continue
            self._skip_seen.append(key)
            reason = a["reason"]
            if reason.startswith("solo:"):
                text = f"tek bot ({reason[5:]}) puan {a['score']:.2f}; tek başına {a['threshold'] * brain.SOLO_FACTOR:.2f} gerekir"
            elif reason.startswith("weak:"):
                text = f"puan {a['score']:.2f} < eşik {a['threshold']:.2f} ({reason[5:]})"
            else:
                text = "hedef komisyon ve kaymayı karşılamıyor"
            self.decide("STRATEJİ MÜDÜRÜ", "SKIP", symbol, "REDDEDİLDİ · " + text, now)

    def decide(self, by, action, symbol, reason, now=None):
        """Karar günlüğü: every manager decision is recorded with its reason."""
        self.decisions.appendleft({"ts": now or time.time(), "by": by, "action": action,
                                   "symbol": symbol, "reason": reason})

    async def candles_limited(self, client, symbol, semaphore, limit=250):
        async with semaphore:
            return await self.candles(client, symbol, limit)

    async def candles(self, client, symbol, limit=250):
        response = await client.get(f"{BINANCE}/api/v3/klines",
            params={"symbol": symbol, "interval": INTERVAL, "limit": limit})
        response.raise_for_status()
        # Drop the still-forming candle to avoid look-ahead/repainting.
        rows = response.json()[:-1]
        return [[int(x[0]), float(x[1]), float(x[2]), float(x[3]),
                 float(x[4]), float(x[5]), int(x[6])] for x in rows]

    async def fetch_spreads(self, client, binance_btc=None):
        """Borsa radarı: BTC on Binance, Bybit and Coinbase; the Coinbase premium is a sentiment signal."""
        async def get(url, params, pick):
            try:
                response = await client.get(url, params=params, timeout=8)
                response.raise_for_status()
                return float(pick(response.json()))
            except Exception:
                return None
        binance, bybit, coinbase = await asyncio.gather(
            get(f"{BINANCE}/api/v3/ticker/price", {"symbol": "BTCUSDT"}, lambda j: j["price"]),
            get("https://api.bybit.com/v5/market/tickers", {"category": "spot", "symbol": "BTCUSDT"},
                lambda j: j["result"]["list"][0]["lastPrice"]),
            get("https://api.exchange.coinbase.com/products/BTC-USD/ticker", None, lambda j: j["price"]))
        binance = binance or binance_btc
        self.spreads = {
            "binance": binance, "bybit": bybit, "coinbase": coinbase, "ts": time.time(),
            "bybit_pct": (bybit / binance - 1) * 100 if bybit and binance else None,
            "coinbase_premium_pct": (coinbase / binance - 1) * 100 if coinbase and binance else None,
        }

    async def fetch_books(self, symbols):
        books = {}
        async with httpx.AsyncClient(timeout=10) as client:
            async def one(symbol):
                try:
                    response = await client.get(f"{BINANCE}/api/v3/depth", params={"symbol": symbol, "limit": 50})
                    response.raise_for_status()
                    data = response.json()
                    books[symbol] = {"bids": [[float(p), float(q)] for p, q in data.get("bids", [])],
                                     "asks": [[float(p), float(q)] for p, q in data.get("asks", [])]}
                except Exception:
                    pass
            await asyncio.gather(*(one(s) for s in symbols))
        return books

    async def fetch_market(self):
        failures = []
        async with httpx.AsyncClient(timeout=25) as client:
            try:
                ranked = await top_volume_symbols(client, 100)
                symbols = [item["symbol"] for item in ranked] or list(SYMBOLS)
                self.changes_24h = {item["symbol"]: item.get("change_24h_pct", 0.0) for item in ranked}
            except Exception as exc:
                failures.append(f"24h volume ranking: {str(exc)[:100]}")
                symbols = list(SYMBOLS)
            held = [p["symbol"] for p in self.store.positions()]
            for extra in ["BTCUSDT", *held]:
                if extra not in symbols:
                    symbols.append(extra)
            semaphore = asyncio.Semaphore(12)
            fetched = await asyncio.gather(
                *(self.candles_limited(client, s, semaphore) for s in symbols),
                return_exceptions=True)
            try:
                await self.fetch_spreads(client)
            except Exception as exc:
                failures.append(f"spreads: {str(exc)[:80]}")
        market = {}
        for symbol, rows in zip(symbols, fetched):
            if isinstance(rows, Exception):
                failures.append(f"{symbol}: {str(rows)[:100]}")
            elif rows:
                market[symbol] = rows
        return market, failures

    async def cycle(self, market=None, now=None):
        async with self.lock:
            failures = []
            if market is None:
                market, failures = await self.fetch_market()
            if not market:
                raise RuntimeError("Binance mum verisi alınamadı: " + "; ".join(failures))
            prepared = self._analyze(market)
            held = {p["symbol"] for p in self.store.positions()}
            top = [s for s, a in sorted(prepared[1].items(), key=lambda kv: kv[1].get("score", 0), reverse=True)
                   if a.get("signal") == "BUY" and s not in held][:8]
            books = await self.fetch_books(top) if top else {}
            self._process(market, failures, now or time.time(), books=books, prepared=prepared)

    def _analyze(self, market):
        weights, params = self.store.weights(), self.store.params()
        # Piyasa Müdürü: BTC regime + market breadth (share of pairs above their EMA50).
        self.regime = brain.market_regime(market.get("BTCUSDT"))
        feats = {s: brain.features(rows) for s, rows in market.items()}
        above = [f["close"][-1] > f["ema50"][-1] for f in feats.values() if f["ema50"] and f["ema50"][-1]]
        self.breadth = sum(above) / len(above) if above else None
        if self.breadth is None:
            self.mood, boost = "neutral", 0.0
        elif self.breadth < 0.35:
            self.mood, boost = "weak", 0.2
        elif self.breadth > 0.6:
            self.mood, boost = "strong", -0.05
        else:
            self.mood, boost = "neutral", 0.0
        premium = (self.spreads or {}).get("coinbase_premium_pct")
        if premium is not None:
            if premium >= 0.05:
                boost -= 0.05      # US spot buyers paying up: supportive
            elif premium <= -0.10:
                boost += 0.10      # US selling pressure: be stricter
        # Strateji Müdürü: every bot votes, weighted by its learned performance. Coins must
        # also keep up with BTC over the last 9h (relative strength).
        btc = feats.get("BTCUSDT")
        btc_roc = btc["roc36"][-1] if btc and btc["roc36"] else None
        analyses = {s: brain.evaluate(rows, weights, params, self.regime, f=feats[s],
                                      threshold_boost=boost,
                                      btc_roc36=None if s == "BTCUSDT" else btc_roc)
                    for s, rows in market.items()}
        return feats, analyses

    def _process(self, market, failures, now, books=None, prepared=None):
        store = self.store
        params = store.params()
        feats, analyses = prepared or self._analyze(market)
        self._log_skips(analyses, now)
        self.last_votes = {name: sum(1 for a in analyses.values() if name in a.get("strategies", {}))
                           for name in STRATEGIES}
        self.last_analysis = analyses
        self.last_scan_failures = failures
        self.marks = {s: rows[-1][4] for s, rows in market.items()}

        # 1) Manage open positions bar by bar (stop/target/trailing), then time/trend exits.
        for pos in store.positions():
            rows = market.get(pos["symbol"])
            if not rows:
                continue
            f = feats[pos["symbol"]]
            live = dict(pos)
            exit_price, reason = None, None
            for i, bar in enumerate(rows):
                if bar[6] <= pos["last_bar"]:
                    continue
                exit_price, reason = brain.step_exit(live, bar, f["atr"][i], params["stop_atr"])
                live["last_bar"] = bar[6]
                if exit_price is not None:
                    break
            if exit_price is None:
                close = rows[-1][4]
                risk = live["entry"] - live["initial_stop"]
                held_bars = (rows[-1][6] - pos["opened"] * 1000) / BAR_MS
                a = analyses.get(pos["symbol"], {})
                if held_bars >= brain.MAX_HOLD_BARS and close < live["entry"] + 0.3 * risk:
                    exit_price, reason = close, "time_exit"
                elif a.get("reason") == "bear_market_filter" and close < (a.get("ema50") or 0):
                    exit_price, reason = close, "trend_exit"
            if exit_price is not None:
                result = store.sell(pos["symbol"], exit_price * (1 - SLIPPAGE), reason)
                if result:
                    self.decide("YÜRÜTME MÜDÜRÜ", "SELL", pos["symbol"],
                                f"{reason} · {result[0]:+.2f} USDT ({result[1]:+.2f}R)", now)
            else:
                store.update_position(pos["symbol"], live["stop"], live["highest"], live["last_bar"])

        # 2) Account state, circuit breakers.
        state = store.state()
        positions = {p["symbol"]: p for p in store.positions()}
        cash = state["cash"]
        equity = cash + sum(p["qty"] * self.marks.get(s, p["entry"]) for s, p in positions.items())
        today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        day_key, day_start = state["day_key"], state["day_start_equity"]
        if today != day_key:
            day_key, day_start = today, equity
        peak = max(state["peak_equity"], equity)
        halted_until, halt_reason = state["halted_until"], state["halt_reason"]
        risk_mult = state["risk_mult"]
        if halted_until and now >= halted_until:
            # Cooldown over: rebase the peak so one old drawdown cannot block trading forever.
            halted_until, halt_reason, peak = 0, None, equity
            risk_mult = min(risk_mult, 0.5)
        drawdown = (peak - equity) / peak if peak else 0
        daily_loss = (day_start - equity) / day_start if day_start else 0
        if not halted_until and drawdown >= MAX_DRAWDOWN:
            halted_until, halt_reason = now + DRAWDOWN_COOLDOWN, "drawdown"
            self.decide("RİSK MÜDÜRÜ", "HALT", "-", f"%{drawdown*100:.1f} düşüş: 6 saat yeni alım yok", now)
        halted = bool(halted_until) or daily_loss >= MAX_DAILY_LOSS
        if equity <= START_BALANCE * KILL_FRACTION:
            # Owner rule: losing half of the money stops and cancels the engine.
            if state["enabled"]:
                self.decide("RİSK MÜDÜRÜ", "KILL", "-", f"Varlık {equity:.2f} USDT: başlangıcın yarısı kaybedildi, motor iptal edildi", now)
            store.update_state(enabled=0)
            halted, halt_reason = True, "kill_switch"
        if halt_reason != "kill_switch" and state["halt_reason"] == "kill_switch" and not state["enabled"]:
            halted, halt_reason = True, "kill_switch"
        if daily_loss >= MAX_DAILY_LOSS and not halted_until:
            halt_reason = "daily_loss"
        elif not halted_until:
            halt_reason = None

        # 3) New entries, best score first.
        if not halted and len(positions) < MAX_POSITIONS:
            candidates = sorted(
                ((s, a) for s, a in analyses.items()
                 if a.get("signal") == "BUY" and s not in positions),
                key=lambda item: item[1]["score"], reverse=True)
            for symbol, a in candidates:
                if len(positions) >= MAX_POSITIONS:
                    break
                # Risk Müdürü vetoes.
                if now - store.last_loss_exit(symbol) < LOSS_COOLDOWN:
                    continue
                change = self.changes_24h.get(symbol, 0.0)
                if change > MAX_PUMP_24H:
                    self.decide("RİSK MÜDÜRÜ", "VETO", symbol, f"24s'te %{change:.0f} yükselmiş; tepeden alım yok", now)
                    continue
                invested = sum(p["qty"] * self.marks.get(s, p["entry"]) for s, p in positions.items())
                if invested >= equity * MAX_EXPOSURE:
                    self.decide("RİSK MÜDÜRÜ", "VETO", symbol, f"toplam pozisyon %{MAX_EXPOSURE*100:.0f} sınırında", now)
                    break
                price, vol = a["price"], a["atr"]
                stop_distance = max(vol * params["stop_atr"], price * 0.006)
                confidence = min(1.5, a["score"] / max(a["threshold"], 0.1))
                regime_mult = 0.5 if self.regime == "risk_off" else 1.0
                risk_budget = equity * RISK_FRACTION * risk_mult * regime_mult * confidence
                slip = SLIPPAGE
                book = (books or {}).get(symbol)
                if book is not None:
                    planned = min(equity * MAX_ALLOC_FRACTION, cash)
                    est = estimate_book_slippage(book, planned)
                    if est is None or est > MAX_CEX_SLIPPAGE:
                        self.decide("RİSK MÜDÜRÜ", "SKIP", symbol,
                                    f"REDDEDİLDİ · tahmini kayma %{(est or 1)*100:.2f}, sınır %{MAX_CEX_SLIPPAGE*100:.1f}", now)
                        continue
                    slip = max(SLIPPAGE, est)
                execution = price * (1 + slip)
                qty = min(risk_budget / stop_distance,
                          equity * MAX_ALLOC_FRACTION / execution,
                          (equity * MAX_EXPOSURE - invested) / execution,
                          cash / (execution * (1 + FEE_RATE)))
                if qty <= 0 or qty * execution < MIN_NOTIONAL:
                    continue
                fee = qty * execution * FEE_RATE
                strategies = ",".join(a["strategies"].keys())
                if store.buy(symbol, qty, execution, fee, execution - stop_distance,
                             execution + stop_distance * params["tp_r"], a["reason"],
                             strategies, qty * stop_distance, a.get("close_time", 0),
                             a["score"]):
                    cash = store.state()["cash"]
                    positions[symbol] = store.position(symbol)
                    bots = ", ".join(brain.BOT_NAMES.get(n, n) for n in a["strategies"])
                    self.decide("GENEL MÜDÜR", "BUY", symbol,
                                f"puan {a['score']:.2f}/{a['threshold']:.2f} · {bots} · {qty * execution:.2f} USDT", now)

        state = store.state()
        equity = state["cash"] + sum(p["qty"] * self.marks.get(p["symbol"], p["entry"])
                                     for p in store.positions())
        store.update_state(peak_equity=max(peak, equity), day_key=day_key,
                           day_start_equity=day_start, last_cycle=now, last_error=None,
                           halted_until=halted_until, halt_reason=halt_reason,
                           risk_mult=risk_mult, regime=self.regime)
        store.record_equity(equity, state["cash"])

    # ---- self-improvement
    def optimize_due(self, now=None):
        return (now or time.time()) - self.store.state()["last_optimize"] >= OPTIMIZE_EVERY

    async def optimize(self):
        if self.optimizing:
            return {"adopted": False, "note": "Optimizasyon zaten çalışıyor"}
        self.optimizing = True
        try:
            ranked = sorted(self.last_analysis, key=lambda s: s != "BTCUSDT")[:OPTIMIZER_SYMBOLS]
            if not ranked:
                ranked = list(SYMBOLS)
            async with httpx.AsyncClient(timeout=30) as client:
                semaphore = asyncio.Semaphore(6)
                fetched = await asyncio.gather(
                    *(self.candles_limited(client, s, semaphore, 1000) for s in ranked),
                    return_exceptions=True)
            datasets = [rows for rows in fetched if not isinstance(rows, Exception) and rows]
            return await asyncio.to_thread(self.optimize_on, datasets)
        finally:
            self.optimizing = False

    def optimize_on(self, datasets):
        report = brain.optimize(datasets, self.store.weights(), self.store.params())
        if report.get("adopted"):
            self.store.set_params(report["params"])
        if report.get("per_strategy"):
            self.store.set_backtest_stats(report["per_strategy"])
        self.store.record_optimizer(report)
        return report

    # ---- views
    def status(self):
        state = self.store.state()
        positions = []
        unrealized = 0.0
        for p in self.store.positions():
            mark = self.marks.get(p["symbol"], p["entry"])
            pnl = p["qty"] * mark * (1 - FEE_RATE) - p["qty"] * p["entry"] * (1 + FEE_RATE)
            unrealized += pnl
            positions.append({**p, "mark": mark, "market_value": p["qty"] * mark,
                              "unrealized_pnl": pnl})
        totals = self.store.trade_totals()
        positions_value = sum(p["market_value"] for p in positions)
        equity = state["cash"] + positions_value
        params = self.store.params()
        return {
            "mode": "paper-only", "auto_enabled": bool(state["enabled"]),
            "initial_balance_usdt": START_BALANCE, "cash_usdt": round(state["cash"], 4),
            "positions_value_usdt": round(positions_value, 4), "equity_usdt": round(equity, 4),
            "total_pnl_usdt": round(equity - START_BALANCE, 4),
            "total_pnl_pct": round((equity - START_BALANCE) / START_BALANCE * 100, 3),
            "realized_pnl_usdt": round(totals["realized"], 4),
            "unrealized_pnl_usdt": round(unrealized, 4), "fees_paid_usdt": round(totals["fees"], 4),
            "closed_trades": totals["closed"], "trade_count": totals["n"],
            "bought_usdt": round(totals["bought"], 4),
            "win_rate": round(totals["wins"] / totals["closed"], 4) if totals["closed"] else None,
            "positions": positions, "recent_trades": self.store.trades(),
            "last_cycle": state["last_cycle"], "last_error": state["last_error"],
            "halted": bool(state["halted_until"]) or state["halt_reason"] == "daily_loss",
            "halt_reason": state["halt_reason"], "regime": state["regime"] or self.regime,
            "risk": {"risk_per_trade": RISK_FRACTION, "risk_multiplier": round(state["risk_mult"], 3),
                     "max_daily_loss": MAX_DAILY_LOSS, "max_drawdown": MAX_DRAWDOWN,
                     "max_positions": MAX_POSITIONS, "minimum_buy_score": params["threshold"]},
            "scan_universe": 100, "scan_interval_seconds": SCAN_INTERVAL,
            "strategy": {"name": "adaptive_ensemble", "features": list(brain.STRATEGY_LABELS.values()),
                         "stop": f"{params['stop_atr']:.2f} x ATR + trailing",
                         "take_profit": f"{params['tp_r']:.2f}R",
                         "position_sizing": "0.6% equity risk x confidence x risk multiplier, max 20% equity"},
            "live_trading_enabled": False,
        }

    def organization(self):
        """APEX-style command structure: CEO -> managers -> sub-agent bots."""
        status = self.status()
        learning = self.learning()
        params = learning["params"]
        analyses = self.last_analysis
        candidates = sorted((s for s, a in analyses.items() if a.get("signal") == "BUY"),
                            key=lambda s: analyses[s].get("score", 0), reverse=True)
        active = [b for b in learning["strategies"] if not b["suspended"]]
        best = max(active or learning["strategies"], key=lambda b: b["weight"])
        regime_tr = {"risk_on": "BTC güçlü", "neutral": "BTC nötr", "risk_off": "BTC zayıf"}.get(status["regime"], "BTC nötr")
        mood_tr = {"strong": "geniş katılımlı yükseliş", "weak": "zayıf piyasa, eşik +0.20",
                   "neutral": "dengeli piyasa"}[self.mood]
        breadth = f"%{self.breadth*100:.0f}" if self.breadth is not None else "—"
        if status["halted"]:
            ceo_state, ceo_detail = "KORUMA", "Risk Müdürü yeni alımları durdurdu; mevcut pozisyonlar yönetiliyor"
        elif not status["auto_enabled"]:
            ceo_state, ceo_detail = "BEKLEMEDE", "Motor durdurulmuş; ÖZET'ten BAŞLAT"
        elif candidates:
            ceo_state, ceo_detail = "ALIM ARIYOR", f"{len(candidates)} onaylı aday: " + ", ".join(c.removesuffix('USDT') for c in candidates[:4])
        else:
            ceo_state, ceo_detail = "İZLİYOR", "Eşiği geçen fırsat yok; zorla işlem açılmaz"
        exposure = status["positions_value_usdt"] / status["equity_usdt"] * 100 if status["equity_usdt"] else 0
        managers = [
            {"id": "market", "name": "PİYASA MÜDÜRÜ", "state": self.mood.upper(),
             "detail": f"{regime_tr} · EMA50 üstü {breadth} · {mood_tr}"},
            {"id": "strategy", "name": "STRATEJİ MÜDÜRÜ", "state": f"{len(active)}/{len(learning['strategies'])} BOT",
             "detail": f"Botların ağırlıklı oylarını toplar; eşik {params['threshold']:.2f} · en güçlü {best['bot']}"},
            {"id": "risk", "name": "RİSK MÜDÜRÜ", "state": "HALT" if status["halted"] else "ONAY",
             "detail": f"Pozisyon %{exposure:.0f}/{MAX_EXPOSURE*100:.0f} · risk x{status['risk']['risk_multiplier']:.2f} · 24s pompa >%{MAX_PUMP_24H:.0f} veto"},
            {"id": "execution", "name": "YÜRÜTME MÜDÜRÜ", "state": f"{len(status['positions'])} POZ",
             "detail": f"Stop {params['stop_atr']:.2f} ATR · hedef {params['tp_r']:.2f}R · başa baş ve iz süren stop"},
            {"id": "performance", "name": "PERFORMANS MÜDÜRÜ", "state": f"NESİL {learning['generation']}",
             "detail": f"{len(learning['strategies']) - len(active)} bot askıda · 6 saatte bir optimizasyon"},
        ]
        return {"ceo": {"id": "ceo", "name": "GENEL MÜDÜR (CEO)", "state": ceo_state, "detail": ceo_detail},
                "managers": managers, "bots": learning["strategies"],
                "decisions": list(self.decisions)[:30], "candidates": candidates}

    def learning(self):
        stats = self.store.strategy_stats()
        weights = self.store.raw_weights()
        benched = self.store.suspended()
        runs = self.store.optimizer_runs(5)
        state = self.store.state()
        strategies = []
        for name in STRATEGIES:
            s = stats[name]
            strategies.append({
                "name": name, "label": brain.STRATEGY_LABELS[name], "bot": brain.BOT_NAMES[name],
                "suspended": name in benched, "votes_now": self.last_votes.get(name, 0),
                "weight": round(weights[name], 3), "trades": s["n"],
                "win_rate": round(s["wins"] / s["n"], 4) if s["n"] else None,
                "expectancy_r": round(s["sum_r"] / s["n"], 4) if s["n"] else None,
                "profit_factor": round(s["gross_win_r"] / s["gross_loss_r"], 3) if s["gross_loss_r"] else None,
                "backtest_trades": s["bt_n"],
                "backtest_expectancy_r": round(s["bt_sum_r"] / s["bt_n"], 4) if s["bt_n"] else None,
            })
        return {
            "generation": self.store.generation(), "params": self.store.params(),
            "strategies": strategies, "optimizing": self.optimizing,
            "last_optimize": state["last_optimize"] or None,
            "next_optimize": (state["last_optimize"] + OPTIMIZE_EVERY) if state["last_optimize"] else None,
            "runs": [{"ts": r["ts"], "adopted": bool(r["adopted"]), "params": r["params"],
                      "note": r["report"].get("note"), "train": r["report"].get("train"),
                      "test": r["report"].get("test"), "symbols": r["report"].get("symbols")}
                     for r in runs],
            "regime": state["regime"] or self.regime,
            "risk_multiplier": round(state["risk_mult"], 3),
        }


def estimate_book_slippage(book, notional):
    """Cost of buying `notional` USDT by walking the asks, versus the mid price."""
    bids, asks = book.get("bids") or [], book.get("asks") or []
    if not bids or not asks or notional <= 0:
        return None
    mid = (bids[0][0] + asks[0][0]) / 2
    remaining, cost, qty = notional, 0.0, 0.0
    for price, size in asks:
        take = min(remaining, price * size)
        cost += take
        qty += take / price
        remaining -= take
        if remaining <= 1e-9:
            break
    if remaining > 1e-9 or qty <= 0:
        return None     # book too thin to fill
    return (cost / qty) / mid - 1


# Back-compat helpers used by tests and older imports.
def ema(values, period):
    series = brain.ema_series(values, period)
    return series[-1] if series else None


def rsi(values, period=14):
    series = brain.rsi_series(values, period)
    return series[-1] if series else None


def analyze(candles, weights=None, params=None, regime="neutral"):
    return brain.evaluate(candles, weights or {s: 1.0 for s in STRATEGIES},
                          params or dict(brain.DEFAULT_PARAMS), regime)


engine = PaperEngine()


async def auto_loop():
    while True:
        dex_state = engine.dex.store.state()
        if dex_state["enabled"] and not dex_state["cancelled"]:
            try:
                await engine.dex.cycle()
            except Exception as exc:
                engine.dex.store.update(last_error=str(exc)[:300])
        if engine.store.state()["enabled"]:
            try:
                await engine.cycle()
            except Exception as exc:
                engine.store.set_error(exc)
            if engine.optimize_due() and not engine.optimizing:
                async def run_optimizer():
                    try:
                        await engine.optimize()
                    except Exception as exc:
                        engine.store.set_error(f"optimizer: {exc}")
                engine.optimizer_task = asyncio.create_task(run_optimizer())
        await asyncio.sleep(SCAN_INTERVAL)

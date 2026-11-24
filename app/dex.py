"""DEX radarı: paper-only trial of new Solana tokens with hard safety rules.

Data comes from public APIs only (DexScreener for pairs, RugCheck for token safety).
There is no wallet, no private key and no on-chain transaction anywhere in this module.

Owner rule: if this virtual wallet loses half of its starting balance, every position is
closed and the radar cancels itself permanently (until the owner explicitly re-arms it).
"""
import asyncio
import sqlite3
import time

import httpx

DEX_START = 1000.0
KILL_FRACTION = 0.5           # owner rule: half the money gone -> stop and cancel
MAX_POSITIONS = 5
POSITION_FRACTION = 0.10      # at most 10% of the DEX wallet per token
MAX_POOL_SHARE = 0.02         # never more than 2% of the pool's liquidity
MAX_SLIPPAGE = 0.02           # estimated price impact cap per side
SWAP_FEE = 0.003              # DEX swap fee + priority fee allowance per side
STOP_LOSS = 0.15
TAKE_PROFIT = 0.40
TRAIL_START = 0.20
TRAIL_GAP = 0.12
MAX_HOLD = 6 * 3600
LIQUIDITY_EXIT = 0.5          # pool liquidity halving after entry = rug signal -> exit
MIN_LIQUIDITY = 30_000
MIN_VOLUME_H1 = 50_000
MIN_AGE = 10 * 60
MAX_AGE = 24 * 3600
MAX_FDV = 20_000_000
MIN_BUYS_M5 = 20
MIN_BUY_RATIO = 1.3
REBUY_COOLDOWN = 24 * 3600
RUG_CACHE_SECONDS = 1800
CHAIN = "solana"

DEXSCREENER = "https://api.dexscreener.com"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"


def price_impact(size_usd, liquidity_usd):
    """Constant-product estimate: buying `size` against the quote half of the pool."""
    side = liquidity_usd / 2
    return size_usd / (side + size_usd) if side > 0 else 1.0


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def screen(pair, now):
    """SCANNER + filters. Returns (ok, reason, score)."""
    liquidity = _num((pair.get("liquidity") or {}).get("usd"))
    volume_h1 = _num((pair.get("volume") or {}).get("h1"))
    m5 = (pair.get("txns") or {}).get("m5") or {}
    buys, sells = _num(m5.get("buys")), _num(m5.get("sells"))
    change = pair.get("priceChange") or {}
    ch_m5, ch_h1 = _num(change.get("m5")), _num(change.get("h1"))
    created = _num(pair.get("pairCreatedAt")) / 1000
    age = now - created if created else None
    fdv = _num(pair.get("fdv") or pair.get("marketCap"))
    if pair.get("chainId") != CHAIN:
        return False, "zincir solana değil", 0
    if _num(pair.get("priceUsd")) <= 0:
        return False, "fiyat yok", 0
    if liquidity < MIN_LIQUIDITY:
        return False, f"likidite ${liquidity:,.0f} < ${MIN_LIQUIDITY:,.0f}", 0
    if age is None or age < MIN_AGE:
        return False, "çok yeni (10 dk'dan genç)", 0
    if age > MAX_AGE:
        return False, "24 saatten eski", 0
    if volume_h1 < MIN_VOLUME_H1:
        return False, f"1s hacim ${volume_h1:,.0f} düşük", 0
    if fdv and fdv > MAX_FDV:
        return False, f"değerleme ${fdv/1e6:.0f}M çok yüksek", 0
    if buys < MIN_BUYS_M5 or buys / (sells + 1) < MIN_BUY_RATIO:
        return False, f"5dk alım/satım {buys:.0f}/{sells:.0f} zayıf", 0
    if not 5 <= ch_h1 <= 80:
        return False, f"1s değişim %{ch_h1:.0f} aralık dışı (5-80)", 0
    if not 0 < ch_m5 < 25:
        return False, f"5dk değişim %{ch_m5:.0f}: momentum yok ya da tepe", 0
    score = min(buys / (sells + 1), 4) + min(volume_h1 / liquidity, 5) + ch_h1 / 40
    reason = f"hacim/likidite {volume_h1/liquidity:.1f}x · alım/satım {buys:.0f}/{sells:.0f} · 1s %{ch_h1:.0f}"
    return True, reason, round(score, 3)


def rug_verdict(report):
    """RUG CHECK: nothing executes before a pass. Missing report = fail."""
    if not report:
        return False, "RugCheck raporu alınamadı"
    risks = report.get("risks") or []
    danger = [r.get("name", "?") for r in risks if str(r.get("level", "")).lower() == "danger"]
    if danger:
        return False, "tehlike: " + ", ".join(danger[:3])
    text = " ".join(str(r.get("name", "")).lower() for r in risks)
    if "mint authority" in text:
        return False, "mint yetkisi açık"
    if "freeze authority" in text:
        return False, "dondurma yetkisi açık"
    locked = report.get("lpLockedPct")
    if locked is not None and _num(locked) < 80:
        return False, f"LP kilidi %{_num(locked):.0f} < %80"
    score = report.get("score_normalised", report.get("score"))
    if score is not None and _num(score) > 600:
        return False, f"RugCheck risk puanı {_num(score):.0f}"
    return True, "RugCheck geçti" + (f" · LP %{_num(locked):.0f} kilitli" if locked is not None else "")


class DexStore:
    def __init__(self, path):
        self.path = path
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dex_state (
                id INTEGER PRIMARY KEY CHECK(id=1), cash REAL NOT NULL, start REAL NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0, cancelled INTEGER NOT NULL DEFAULT 0,
                cancel_reason TEXT, last_cycle REAL, last_error TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dex_positions (
                token TEXT PRIMARY KEY, symbol TEXT NOT NULL, pair TEXT, qty REAL NOT NULL,
                entry REAL NOT NULL, cost REAL NOT NULL, peak REAL NOT NULL, liquidity REAL NOT NULL,
                opened REAL NOT NULL, reason TEXT, mark REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dex_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL, symbol TEXT NOT NULL,
                side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL, value REAL NOT NULL,
                pnl REAL NOT NULL, reason TEXT NOT NULL, ts REAL NOT NULL)""")
            if db.execute("SELECT 1 FROM dex_state WHERE id=1").fetchone() is None:
                db.execute("INSERT INTO dex_state(id, cash, start) VALUES(1, ?, ?)", (DEX_START, DEX_START))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def state(self):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM dex_state WHERE id=1").fetchone())

    def update(self, **fields):
        with self.connect() as db:
            db.execute("UPDATE dex_state SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=1",
                       tuple(fields.values()))

    def positions(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM dex_positions ORDER BY opened")]

    def trades(self, limit=40):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM dex_trades ORDER BY id DESC LIMIT ?", (limit,))]

    def last_trade_ts(self, token):
        with self.connect() as db:
            return db.execute("SELECT MAX(ts) FROM dex_trades WHERE token=?", (token,)).fetchone()[0] or 0

    def buy(self, token, symbol, pair, qty, price, cost, liquidity, reason, now):
        with self.connect() as db:
            db.execute("UPDATE dex_state SET cash=cash-? WHERE id=1", (cost,))
            db.execute("INSERT INTO dex_positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (token, symbol, pair, qty, price, cost, price, liquidity, now, reason, price))
            db.execute("""INSERT INTO dex_trades(token,symbol,side,qty,price,value,pnl,reason,ts)
                VALUES(?,?,?,?,?,?,?,?,?)""", (token, symbol, "BUY", qty, price, cost, 0.0, reason, now))

    def sell(self, pos, price, proceeds, reason, now):
        pnl = proceeds - pos["cost"]
        with self.connect() as db:
            db.execute("UPDATE dex_state SET cash=cash+? WHERE id=1", (proceeds,))
            db.execute("DELETE FROM dex_positions WHERE token=?", (pos["token"],))
            db.execute("""INSERT INTO dex_trades(token,symbol,side,qty,price,value,pnl,reason,ts)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (pos["token"], pos["symbol"], "SELL", pos["qty"], price, proceeds, pnl, reason, now))
        return pnl

    def mark(self, token, price, peak):
        with self.connect() as db:
            db.execute("UPDATE dex_positions SET mark=?, peak=? WHERE token=?", (price, peak, token))

    def reset(self):
        with self.connect() as db:
            db.execute("DELETE FROM dex_positions")
            db.execute("DELETE FROM dex_trades")
            db.execute("""UPDATE dex_state SET cash=?, start=?, enabled=0, cancelled=0,
                cancel_reason=NULL, last_error=NULL WHERE id=1""", (DEX_START, DEX_START))


class DexRadar:
    def __init__(self, path, decide):
        self.store = DexStore(path)
        self.decide = decide          # shared decision log with the main desk
        self.lock = asyncio.Lock()
        self.candidates = []
        self.rug_cache = {}
        self.missing = {}

    def equity(self):
        return self.store.state()["cash"] + sum(p["qty"] * (p["mark"] or p["entry"]) for p in self.store.positions())

    # ---- network
    async def fetch(self):
        async with httpx.AsyncClient(timeout=15, headers={"Accept": "application/json"}) as client:
            tokens = []
            for path in ("/token-boosts/latest/v1", "/token-profiles/latest/v1"):
                try:
                    response = await client.get(DEXSCREENER + path)
                    response.raise_for_status()
                    for row in response.json():
                        if row.get("chainId") == CHAIN and row.get("tokenAddress") not in tokens:
                            tokens.append(row.get("tokenAddress"))
                except Exception:
                    continue
            held = [p["token"] for p in self.store.positions()]
            wanted = list(dict.fromkeys(held + tokens))[:60]
            pairs = []
            for i in range(0, len(wanted), 30):
                chunk = ",".join(t for t in wanted[i:i + 30] if t)
                if not chunk:
                    continue
                response = await client.get(f"{DEXSCREENER}/latest/dex/tokens/{chunk}")
                response.raise_for_status()
                body = response.json()
                pairs.extend((body.get("pairs") or []) if isinstance(body, dict) else body)
            best = {}
            for pair in pairs:
                token = (pair.get("baseToken") or {}).get("address")
                if pair.get("chainId") != CHAIN or not token:
                    continue
                if token not in best or _num((pair.get("liquidity") or {}).get("usd")) > \
                        _num((best[token].get("liquidity") or {}).get("usd")):
                    best[token] = pair
            now = time.time()
            reports = {}
            passing = [t for t, p in best.items() if t not in held and screen(p, now)[0]]
            for token in passing[:6]:
                cached = self.rug_cache.get(token)
                if cached and now - cached[0] < RUG_CACHE_SECONDS:
                    reports[token] = cached[1]
                    continue
                try:
                    response = await client.get(RUGCHECK.format(token))
                    response.raise_for_status()
                    reports[token] = response.json()
                except Exception:
                    reports[token] = None
                self.rug_cache[token] = (now, reports[token])
            return best, reports

    async def cycle(self):
        async with self.lock:
            state = self.store.state()
            if not state["enabled"] or state["cancelled"]:
                return
            try:
                pairs, reports = await self.fetch()
                self.process(pairs, reports, time.time())
            except Exception as exc:
                self.store.update(last_error=str(exc)[:300])

    # ---- decisions (pure, testable)
    def process(self, pairs, reports, now):
        store = self.store
        state = store.state()
        if state["cancelled"]:
            return

        # EXIT: stop-loss, take-profit, trailing, liquidity pulled, time.
        for pos in store.positions():
            pair = pairs.get(pos["token"])
            if pair is None:
                # A pool that disappears from DexScreener for ~30 scans is treated as a rug.
                self.missing[pos["token"]] = self.missing.get(pos["token"], 0) + 1
                if self.missing[pos["token"]] >= 30:
                    self._close(pos, (pos["mark"] or pos["entry"]) * 0.5, 0, "30 taramadır veri yok: rug varsayıldı", now)
                continue
            self.missing.pop(pos["token"], None)
            price = _num(pair.get("priceUsd"))
            liquidity = _num((pair.get("liquidity") or {}).get("usd"))
            peak = max(pos["peak"], price)
            change = price / pos["entry"] - 1
            reason = None
            if liquidity < pos["liquidity"] * LIQUIDITY_EXIT:
                reason = f"likidite %{(1 - liquidity / pos['liquidity']) * 100:.0f} çekildi (rug riski)"
            elif change <= -STOP_LOSS:
                reason = f"zarar kes %{change*100:.1f}"
            elif change >= TAKE_PROFIT:
                reason = f"kâr al %{change*100:.1f}"
            elif peak >= pos["entry"] * (1 + TRAIL_START) and price <= peak * (1 - TRAIL_GAP):
                reason = f"iz süren stop (zirveden %{(1 - price/peak)*100:.0f})"
            elif now - pos["opened"] >= MAX_HOLD:
                reason = "6 saat doldu"
            if reason:
                self._close(pos, price, liquidity, reason, now)
            else:
                store.mark(pos["token"], price, peak)

        # Owner rule: half of the money lost -> close everything and cancel.
        equity = self.equity()
        if equity <= state["start"] * KILL_FRACTION:
            for pos in store.positions():
                pair = pairs.get(pos["token"]) or {}
                self._close(pos, _num(pair.get("priceUsd")) or (pos["mark"] or pos["entry"]),
                            _num((pair.get("liquidity") or {}).get("usd")), "iptal: tüm pozisyonlar kapatıldı", now)
            reason = f"Varlık {self.equity():.2f} USDT: paranın yarısı kaybedildi, DEX radarı iptal edildi"
            store.update(enabled=0, cancelled=1, cancel_reason=reason, last_cycle=now)
            self.decide("DEX RİSK", "KILL", "-", reason, now)
            return

        # SCAN -> CHECK -> SIZE -> EXEC
        held = {p["token"] for p in store.positions()}
        scored = []
        for token, pair in pairs.items():
            if token in held:
                continue
            ok, why, score = screen(pair, now)
            if ok:
                scored.append((score, token, pair, why))
        scored.sort(key=lambda x: x[0], reverse=True)
        self.candidates = []
        for score, token, pair, why in scored[:8]:
            symbol = (pair.get("baseToken") or {}).get("symbol", "?")
            entry = {"token": token, "symbol": symbol, "score": score, "why": why,
                     "liquidity": _num((pair.get("liquidity") or {}).get("usd")),
                     "price": _num(pair.get("priceUsd")), "url": pair.get("url")}
            self.candidates.append(entry)
            if len(held) >= MAX_POSITIONS:
                entry["verdict"] = "pozisyon sınırı dolu"
                continue
            if now - store.last_trade_ts(token) < REBUY_COOLDOWN:
                entry["verdict"] = "son 24 saatte işlem yapıldı"
                continue
            if token not in reports:
                entry["verdict"] = "RugCheck sırada"
                continue
            rug_ok, rug_why = rug_verdict(reports.get(token))
            if not rug_ok:
                entry["verdict"] = "REDDEDİLDİ · " + rug_why
                self.decide("DEX RUG CHECK", "SKIP", symbol, "REDDEDİLDİ · " + rug_why, now)
                continue
            cash = store.state()["cash"]
            size = min(self.equity() * POSITION_FRACTION, entry["liquidity"] * MAX_POOL_SHARE, cash)
            if size < 5:
                entry["verdict"] = "nakit yetersiz"
                continue
            impact = price_impact(size, entry["liquidity"])
            if impact > MAX_SLIPPAGE:
                entry["verdict"] = f"REDDEDİLDİ · tahmini kayma %{impact*100:.1f}, sınır %{MAX_SLIPPAGE*100:.0f}"
                self.decide("DEX RİSK", "SKIP", symbol, entry["verdict"], now)
                continue
            fill = entry["price"] * (1 + impact)
            qty = size * (1 - SWAP_FEE) / fill
            store.buy(token, symbol, pair.get("pairAddress"), qty, fill, size, entry["liquidity"],
                      f"{why} · {rug_why}", now)
            held.add(token)
            entry["verdict"] = "ALINDI"
            self.decide("DEX EXECUTOR", "BUY", symbol,
                        f"{size:.2f} USDT · kayma %{impact*100:.2f} · {why} · {rug_why}", now)
        store.update(last_cycle=now, last_error=None)

    def _close(self, pos, price, liquidity, reason, now):
        value = pos["qty"] * price
        impact = price_impact(value, liquidity) if liquidity else 0.05
        proceeds = max(value * (1 - SWAP_FEE - impact), 0.0)
        pnl = self.store.sell(pos, price, proceeds, reason, now)
        self.decide("DEX EXIT", "SELL", pos["symbol"], f"{reason} · {pnl:+.2f} USDT", now)

    def status(self):
        state = self.store.state()
        positions = []
        for p in self.store.positions():
            mark = p["mark"] or p["entry"]
            value = p["qty"] * mark
            positions.append({**p, "value": value, "pnl": value - p["cost"],
                              "pnl_pct": (mark / p["entry"] - 1) * 100})
        equity = state["cash"] + sum(p["value"] for p in positions)
        trades = self.store.trades()
        sells = [t for t in trades if t["side"] == "SELL"]
        return {
            "mode": "paper-only", "chain": CHAIN, "enabled": bool(state["enabled"]),
            "cancelled": bool(state["cancelled"]), "cancel_reason": state["cancel_reason"],
            "start_usdt": state["start"], "cash_usdt": round(state["cash"], 4),
            "equity_usdt": round(equity, 4), "pnl_usdt": round(equity - state["start"], 4),
            "pnl_pct": round((equity / state["start"] - 1) * 100, 3),
            "kill_at_usdt": state["start"] * KILL_FRACTION,
            "positions": positions, "trades": trades, "candidates": self.candidates,
            "wins": sum(1 for t in sells if t["pnl"] > 0), "losses": sum(1 for t in sells if t["pnl"] <= 0),
            "last_cycle": state["last_cycle"], "last_error": state["last_error"],
            "rules": {"max_position_pct": POSITION_FRACTION * 100, "max_slippage_pct": MAX_SLIPPAGE * 100,
                      "stop_loss_pct": STOP_LOSS * 100, "take_profit_pct": TAKE_PROFIT * 100,
                      "kill_at_pct_of_start": KILL_FRACTION * 100, "withdrawals": 0,
                      "wallet": "yok (yalnızca sanal)"},
        }

"""Binance TR Spot adapter with hard TRY budget guards.

No withdrawals or transfers are implemented. Live order submission remains disabled
unless explicitly enabled in the server environment after API-key setup and testing.
"""
import hashlib
import hmac
import os
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

BASE_URL = "https://www.binance.tr"
MARKET_DATA_URL = "https://api.binance.me"
DEFAULT_BUDGET_TRY = Decimal("100.00")


def configured() -> bool:
    return bool(os.getenv("BINANCE_TR_API_KEY", "").strip() and
                os.getenv("BINANCE_TR_API_SECRET", "").strip())


def live_enabled() -> bool:
    return os.getenv("BINANCE_TR_LIVE_TRADING", "false").strip().lower() == "true"


def budget_try() -> Decimal:
    try:
        value = Decimal(os.getenv("BINANCE_TR_BUDGET_TRY", "100"))
    except InvalidOperation:
        return DEFAULT_BUDGET_TRY
    return max(Decimal("0"), min(value, DEFAULT_BUDGET_TRY))


def _signed_params(params: dict) -> tuple[dict, dict]:
    key = os.getenv("BINANCE_TR_API_KEY", "").strip()
    secret = os.getenv("BINANCE_TR_API_SECRET", "").strip()
    if not key or not secret:
        raise HTTPException(status_code=503, detail="Binance TR API anahtarı sunucuda yapılandırılmamış")
    values = dict(params)
    values["recvWindow"] = 5000
    values["timestamp"] = int(time.time() * 1000)
    query = urlencode(values)
    values["signature"] = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    return values, {"X-MBX-APIKEY": key}


async def _request(method: str, path: str, params=None, signed=False):
    values = dict(params or {})
    headers = {}
    if signed:
        values, headers = _signed_params(values)
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(method, BASE_URL + path,
                                            params=values if method == "GET" else None,
                                            data=values if method != "GET" else None,
                                            headers=headers)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Binance TR isteği başarısız; API izinlerini ve sembol kurallarını kontrol edin") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance TR bağlantısı kurulamadı") from exc
    if isinstance(payload, dict) and payload.get("code") not in (None, 0, "0"):
        raise HTTPException(status_code=502, detail="Binance TR: " + str(payload.get("msg", "API hatası"))[:180])
    return payload.get("data", payload) if isinstance(payload, dict) else payload


async def account():
    data = await _request("GET", "/open/v1/account/spot", signed=True)
    assets = []
    for item in data.get("accountAssets", []):
        free = Decimal(str(item.get("free", "0")))
        locked = Decimal(str(item.get("locked", "0")))
        if free or locked:
            assets.append({"asset": item["asset"], "free": str(free),
                           "locked": str(locked), "total": str(free + locked)})
    return {
        "connected": True, "exchange": "Binance TR", "account_type": "SPOT",
        "can_trade": bool(data.get("canTrade")),
        "try_maker_commission": data.get("fiatMakerCommission"),
        "try_taker_commission": data.get("fiatTakerCommission"),
        "balances": assets,
        "withdrawals_not_used": True,
    }


_SYMBOLS_CACHE = {"t": 0.0, "v": None}


async def symbols():
    if _SYMBOLS_CACHE["v"] is not None and time.time() - _SYMBOLS_CACHE["t"] < 600:
        return _SYMBOLS_CACHE["v"]
    data = await _request("GET", "/open/v1/common/symbols")
    out = data.get("list", []) if isinstance(data, dict) else data
    _SYMBOLS_CACHE.update(t=time.time(), v=out)
    return out


async def last_price(symbol: str) -> Decimal:
    """Latest trade price from www.binance.tr (light, not on the api.binance.me weight budget)."""
    data = await _request("GET", "/open/v1/market/agg-trades", {"symbol": symbol, "limit": 1})
    rows = data.get("list", []) if isinstance(data, dict) else (data or [])
    if not rows:
        raise HTTPException(status_code=502, detail="Binance TR son fiyat alınamadı")
    return Decimal(str(rows[-1].get("p")))


async def preflight():
    if not configured():
        return {"configured": False, "connected": False, "live_trading_enabled": False,
                "budget_try": str(budget_try()),
                "status": "API anahtarı bekleniyor; gerçek emir gönderilemez."}
    snapshot = await account()
    try_assets = {x["asset"]: Decimal(x["free"]) for x in snapshot["balances"]}
    free_try = try_assets.get("TRY", Decimal("0"))
    return {
        "configured": True, "connected": True, "can_trade": snapshot["can_trade"],
        "budget_try": str(budget_try()), "free_try": str(free_try),
        "live_trading_enabled": live_enabled(),
        "eligible_budget_try": str(min(budget_try(), free_try)),
        "status": ("Gerçek işlem kapalı; önce deneme ve sembol minimumları kontrol edilmeli."
                   if not live_enabled() else
                   "Canlı emir izni açık; otomatik strateji ayrıca güvenlik kontrollerinden geçmeli."),
    }


async def market_buy(symbol: str, spend_try: Decimal):
    """Market BUY using quoteOrderQty, strictly capped at the configured 100 TRY budget."""
    if not live_enabled():
        raise HTTPException(status_code=423, detail="Canlı işlem sunucuda kapalı")
    spend = Decimal(spend_try)
    if spend <= 0 or spend > budget_try() or spend > DEFAULT_BUDGET_TRY:
        raise HTTPException(status_code=400, detail="Emir 100 TL toplam bütçe sınırını aşıyor")
    symbols_list = await symbols()
    meta = next((x for x in symbols_list if x.get("symbol") == symbol), None)
    if not meta or not meta.get("spotTradingEnable", False):
        raise HTTPException(status_code=400, detail="İşlem çifti bulunamadı veya Spot işlemi kapalı")
    quote = str(meta.get("quoteAsset", ""))
    if quote != "TRY":
        raise HTTPException(status_code=400, detail="100 TL bütçeli bot yalnızca TRY kotasyonlu çiftlerde işlem yapabilir")
    filters = {f.get("filterType"): f for f in meta.get("filters", [])}
    notional = filters.get("NOTIONAL", {})
    minimum = Decimal(str(notional.get("minNotional", "0")))
    # Binance TR pair filters are checked live; keep a fee and exit reserve above the minimum.
    if spend <= minimum or spend <= Decimal("10"):
        raise HTTPException(status_code=400, detail=f"Emir reddedildi: Binance TR minimumu {minimum} TRY; emir için komisyon ve çıkış payı korunmalı.")
    wallet = await account()
    if not wallet["can_trade"]:
        raise HTTPException(status_code=403, detail="Binance TR hesabında Spot işlem izni kapalı")
    try_balance = next((Decimal(x["free"]) for x in wallet["balances"] if x["asset"] == "TRY"), Decimal("0"))
    if spend > try_balance:
        raise HTTPException(status_code=400, detail="Kullanılabilir TRY bakiyesi emir tutarından düşük")
    return await _request("POST", "/open/v1/orders",
                          {"symbol": symbol, "side": 0, "type": 2,
                           "quoteOrderQty": format(spend, "f")}, signed=True)


# Binance TR MAIN-market pairs trade on Binance's shared order book, so Binance's public
# candle mirrors carry the same prices when api.binance.me rate-limits or bans an IP (HTTP 418).
BAN = {"until": 0.0}          # latest ban end of any host (shown in status/tests)
HOST_BAN: dict[str, float] = {}  # host -> ban end; a ban on api.binance.me does not block the other mirrors


def _host(url: str) -> str:
    return url.split("/")[2] if "://" in url else url


def banned(url: str) -> float:
    """Ban end for this URL's host (0 when free)."""
    until = HOST_BAN.get(_host(url), 0.0)
    return until if time.time() < until else 0.0


def note_ban(text: str, status: int, url: str = ""):
    """Binance answers 418 with 'IP banned until <ms>'; 429 means back off. Never retry a banned host."""
    import re
    m = re.search(r"until (\d{13})", text or "")
    until = int(m.group(1)) / 1000 if m else time.time() + (120 if status == 429 else 900)
    BAN["until"] = max(BAN["until"], until + 5)
    if url:
        HOST_BAN[_host(url)] = max(HOST_BAN.get(_host(url), 0.0), until + 5)


# data-api.binance.vision is Binance's public market-data host (separate limits), so it goes first;
# api.binance.me (Binance TR) and api.binance.com follow; www.binance.tr only knows NEXT-market pairs.
KLINE_URLS = [
    ("https://data-api.binance.vision/api/v3/klines", False),
    (MARKET_DATA_URL + "/api/v3/klines", False),
    ("https://api.binance.com/api/v3/klines", False),
    (BASE_URL + "/open/v1/market/klines", True),
]


async def public_get(urls, params=None, timeout=15):
    """GET the first non-banned URL that answers 200; records bans. Returns parsed JSON or raises."""
    errors = []
    for url in urls:
        if banned(url):
            errors.append(f"{_host(url)}:ban"); continue
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.get(url, params=params)
            if r.status_code in (418, 429):
                note_ban(r.text, r.status_code, url)
            if r.status_code == 200:
                return r.json()
            errors.append(f"{_host(url)}:{r.status_code}")
        except (httpx.HTTPError, ValueError) as exc:
            errors.append(f"{_host(url)}:{type(exc).__name__}")
    raise RuntimeError("; ".join(errors))


# Last good candles per (symbol, interval). During a Binance IP ban (Render's shared IP gets banned
# by other tenants' traffic) the cached history is extended with www.binance.tr agg-trades, which
# carry the same MAIN-market prices and are not on the banned hosts.
_KCACHE: dict = {}
_IV_MS = {"1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000}


def bars_from_trades(trades, interval_ms: int, start_ms: int):
    """Aggregate agg-trades ({p,q,T}) into kline rows (dicts) starting at bucket start_ms."""
    out = {}
    for t in trades:
        ts = int(t.get("T", 0))
        if ts < start_ms:
            continue
        b = ts - (ts % interval_ms)
        p, q = Decimal(str(t.get("p"))), Decimal(str(t.get("q", 0)))
        r = out.get(b)
        if r is None:
            out[b] = {"open_time": b, "open": p, "high": p, "low": p, "close": p, "volume": q,
                      "close_time": b + interval_ms - 1}
        else:
            r["high"] = max(r["high"], p); r["low"] = min(r["low"], p); r["close"] = p; r["volume"] += q
    return [{**r, **{k: str(r[k]) for k in ("open", "high", "low", "close", "volume")}} for _, r in sorted(out.items())]


def merge_bars(cached, fresh, interval_ms: int, limit: int):
    """Replace/append fresh bars onto the cached series; empty buckets copy the previous close."""
    by = {r["open_time"]: r for r in cached}
    for r in fresh:
        old = by.get(r["open_time"])
        if old is not None and r["open_time"] == cached[-1]["open_time"]:
            r = {**r, "open": old["open"], "high": str(max(Decimal(old["high"]), Decimal(r["high"]))),
                 "low": str(min(Decimal(old["low"]), Decimal(r["low"]))),
                 "volume": str(Decimal(old["volume"]) + Decimal(r["volume"]))} if Decimal(old["volume"]) > 0 else r
        by[r["open_time"]] = r
    keys = sorted(by)
    rows, prev = [], None
    for k in range(keys[0], keys[-1] + 1, interval_ms):
        r = by.get(k)
        if r is None and prev is not None:
            c = prev["close"]
            r = {"open_time": k, "open": c, "high": c, "low": c, "close": c, "volume": "0", "close_time": k + interval_ms - 1}
        if r is not None:
            rows.append(r); prev = r
    return rows[-limit:]


async def _extend_with_trades(symbol: str, interval: str, limit: int):
    cached = _KCACHE.get((symbol, interval))
    iv = _IV_MS.get(interval)
    if not cached or not iv:
        return None
    start = cached[-1]["open_time"]
    if time.time() * 1000 - start > 6 * 3_600_000:      # too old to bridge with trades
        return None
    trades, frm = [], start
    for _ in range(8):
        data = await _request("GET", "/open/v1/market/agg-trades",
                              {"symbol": symbol, "startTime": frm, "limit": 1000})
        page = data.get("list", []) if isinstance(data, dict) else (data or [])
        if not page:
            break
        trades += page
        last = int(page[-1].get("T", 0))
        if len(page) < 1000 or last <= frm:
            break
        frm = last + 1
    rows = merge_bars(cached, bars_from_trades(trades, iv, start), iv, limit)
    now = int(time.time() * 1000)
    while rows and rows[-1]["close_time"] < now - iv:                # quiet market: carry the close forward
        c = rows[-1]["close"]; k = rows[-1]["open_time"] + iv
        rows.append({"open_time": k, "open": c, "high": c, "low": c, "close": c, "volume": "0", "close_time": k + iv - 1})
    rows = rows[-limit:]
    _KCACHE[(symbol, interval)] = rows
    return rows


def kline_sources(symbol: str, interval: str, limit: int):
    """Public candle endpoints in order; the last one takes the underscore symbol."""
    for url, underscore in KLINE_URLS:
        yield url, {"symbol": symbol if underscore else symbol.replace("_", ""),
                    "interval": interval, "limit": limit}


async def klines(symbol: str, interval: str = "15m", limit: int = 120):
    """Public MAIN-market candles. Binance TR documents underscore-free symbols here."""
    allowed = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}
    if interval not in allowed:
        raise HTTPException(status_code=400, detail="Desteklenmeyen mum aralığı")
    meta = next((x for x in await symbols() if x.get("symbol") == symbol), None)
    if not meta or int(meta.get("type", 1)) != 1 or meta.get("quoteAsset") != "TRY":
        raise HTTPException(status_code=400, detail="Yalnızca Binance TR ana pazar TRY pariteleri desteklenir")
    lim = max(30, min(int(limit), 500))
    rows, errors = None, []
    for url, params in kline_sources(symbol, interval, lim):
        if banned(url):
            errors.append(f"{_host(url)}:yasaklı {time.strftime('%H:%M', time.gmtime(banned(url)))} UTC'ye kadar")
            continue
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(url, params=params)
            if response.status_code in (418, 429):
                note_ban(response.text, response.status_code, url)
            if response.status_code != 200:
                errors.append(f"{_host(url)}:{response.status_code}")
                continue
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            errors.append(f"{_host(url)}:{type(exc).__name__}")
            continue
        if isinstance(payload, dict) and payload.get("code") not in (None, 0, "0"):
            errors.append(f"{_host(url)}:code {payload.get('code')}")
            continue
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        if isinstance(data, dict):
            data = data.get("list") or data.get("klines") or []
        if data:
            rows = data
            break
        errors.append(f"{_host(url)}:boş")
    if rows is not None:
        out = [_kline_row(r) for r in rows]
        _KCACHE[(symbol, interval)] = out
        return out
    try:
        bridged = await _extend_with_trades(symbol, interval, lim)
    except Exception as exc:  # noqa: BLE001 - fall through to the error below
        bridged = None
        errors.append(f"agg-trades:{type(exc).__name__}")
    if bridged:
        return bridged
    raise HTTPException(status_code=502, detail="Binance TR mum verisi alınamadı: " + "; ".join(errors)[:300])


def _kline_row(r):
    if isinstance(r, dict):
        g = lambda *k: next((r[x] for x in k if x in r), 0)
        return {"open_time": int(g("openTime", "t")), "open": str(g("open", "o")), "high": str(g("high", "h")),
                "low": str(g("low", "l")), "close": str(g("close", "c")), "volume": str(g("volume", "v")),
                "close_time": int(g("closeTime", "T"))}
    return {"open_time": int(r[0]), "open": str(r[1]), "high": str(r[2]),
            "low": str(r[3]), "close": str(r[4]), "volume": str(r[5]),
            "close_time": int(r[6])}


async def market_sell(symbol: str, quantity: Decimal):
    """Market SELL of an owned base asset; quantity is capped by free balance."""
    if not live_enabled():
        raise HTTPException(status_code=423, detail="Canlı işlem sunucuda kapalı")
    qty = Decimal(quantity)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="Satış miktarı geçersiz")
    meta = next((x for x in await symbols() if x.get("symbol") == symbol), None)
    if not meta or not meta.get("spotTradingEnable", False) or meta.get("quoteAsset") != "TRY":
        raise HTTPException(status_code=400, detail="İşlem çifti bulunamadı veya TRY Spot işlemi kapalı")
    wallet = await account()
    if not wallet["can_trade"]:
        raise HTTPException(status_code=403, detail="Binance TR hesabında Spot işlem izni kapalı")
    base = meta.get("baseAsset")
    free_base = next((Decimal(x["free"]) for x in wallet["balances"] if x["asset"] == base), Decimal("0"))
    if qty > free_base:
        raise HTTPException(status_code=400, detail="Satış miktarı kullanılabilir coin bakiyesinden fazla")
    filters = {f.get("filterType"): f for f in meta.get("filters", [])}
    lot = filters.get("MARKET_LOT_SIZE") or filters.get("LOT_SIZE", {})
    step = Decimal(str(lot.get("stepSize", "0")))
    minimum = Decimal(str(lot.get("minQty", "0")))
    if step > 0:
        qty = (qty // step) * step
    if qty < minimum or qty <= 0:
        raise HTTPException(status_code=400, detail="Satış miktarı paritenin minimum lot kuralının altında")
    return await _request("POST", "/open/v1/orders",
                          {"symbol": symbol, "side": 1, "type": 2,
                           "quantity": format(qty, "f")}, signed=True)

async def order_detail(order_id: str):
    """Query exchange-side order status after submission; never assume an order filled."""
    return await _request("GET", "/open/v1/orders/detail",
                          {"orderId": str(order_id)}, signed=True)


async def order_detail_by_client_id(client_id: str):
    """Recover an order using Binance TR's documented clientId query."""
    if not client_id or len(client_id) > 64:
        raise HTTPException(status_code=400, detail="clientId geçersiz")
    return await _request("GET", "/open/v1/orders/detail",
                          {"clientId": client_id}, signed=True)


async def order_trades(symbol: str, order_id: str):
    """Return exchange fills including per-fill commission for reconciliation."""
    return await _request("GET", "/open/v1/orders/trades",
                          {"symbol": symbol, "orderId": str(order_id), "limit": 1000},
                          signed=True)


async def all_orders(symbol: str, order_type: int = -1, limit: int = 500):
    """Read exchange order history; never resubmits or changes an order."""
    if not symbol or order_type not in {-1, 1, 2}:
        raise HTTPException(status_code=400, detail="Emir geçmişi parametreleri geçersiz")
    return await _request("GET", "/open/v1/orders",
                          {"symbol": symbol, "type": order_type,
                           "limit": max(1, min(int(limit), 1000))}, signed=True)


async def oco_sell(symbol: str, quantity: Decimal, take_profit: Decimal,
                   stop_price: Decimal, stop_limit_price: Decimal):
    """Place exchange-native OCO exits for an existing spot balance."""
    if not live_enabled():
        raise HTTPException(status_code=423, detail="Canlı işlem sunucuda kapalı")
    qty, tp, stop, stop_limit = map(Decimal, (quantity, take_profit, stop_price, stop_limit_price))
    if min(qty, tp, stop, stop_limit) <= 0 or not stop_limit < stop < tp:
        raise HTTPException(status_code=400, detail="OCO fiyat sırası geçersiz")
    meta = next((x for x in await symbols() if x.get("symbol") == symbol), None)
    if (not meta or not meta.get("spotTradingEnable", False)
            or not meta.get("ocoEnable", False) or meta.get("quoteAsset") != "TRY"):
        raise HTTPException(status_code=400, detail="Parite TRY Spot ve OCO işlemlerine açık olmalı")
    wallet = await account()
    if not wallet["can_trade"]:
        raise HTTPException(status_code=403, detail="Binance TR hesabında Spot işlem izni kapalı")
    base = meta.get("baseAsset")
    free_base = next((Decimal(x["free"]) for x in wallet["balances"] if x["asset"] == base), Decimal("0"))
    filters = {f.get("filterType"): f for f in meta.get("filters", [])}
    lot = filters.get("LOT_SIZE", {})
    step = Decimal(str(lot.get("stepSize", "0")))
    minimum = Decimal(str(lot.get("minQty", "0")))
    if step > 0:
        qty = (qty // step) * step
    if qty < minimum or qty > free_base:
        raise HTTPException(status_code=400, detail="OCO miktarı serbest coin bakiyesi veya lot kuralına uymuyor")
    price_filter = filters.get("PRICE_FILTER", {})
    tick = Decimal(str(price_filter.get("tickSize", "0")))
    if tick > 0:
        tp = (tp // tick) * tick
        stop = (stop // tick) * tick
        stop_limit = (stop_limit // tick) * tick
    if not stop_limit < stop < tp:
        raise HTTPException(status_code=400, detail="Fiyat adımına yuvarlama sonrası OCO sırası bozuldu")
    return await _request("POST", "/open/v1/orders/oco",
                          {"symbol": symbol, "side": 1, "quantity": format(qty, "f"),
                           "price": format(tp, "f"), "stopPrice": format(stop, "f"),
                           "stopLimitPrice": format(stop_limit, "f")}, signed=True)

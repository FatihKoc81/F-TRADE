import asyncio
import os
import subprocess
from pathlib import Path
import json
import re
import time
from decimal import Decimal
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from app.paper import auto_loop, engine, SYMBOLS, INTERVAL, top_volume_symbols
from app import auto_trader, brain, equity, trade_history, try_risk, try_store
from app.binance_tr import account as binance_tr_account, configured as binance_tr_configured, preflight as binance_tr_preflight, budget_try as binance_tr_budget, symbols as binance_tr_symbols, live_enabled as binance_tr_live_enabled, klines as binance_tr_klines, order_detail_by_client_id as binance_tr_order_detail_by_client_id, order_trades as binance_tr_order_trades


@asynccontextmanager
async def lifespan(app: FastAPI):
    try_store.initialize()
    # Respect the persisted user start/stop choice across server restarts.
    # FTRADE_PAPER_LOOP=false on the live Binance TR service: the paper engine scans 100 Binance pairs a
    # minute from the same IP and got it banned (HTTP 418) for the live bot's candles.
    paper_on = _paper_on()
    # Without the paper loop the learning engine runs on the live bot's Binance TR scans instead.
    task = asyncio.create_task(auto_loop() if paper_on else live_learning_loop())
    live_task = asyncio.create_task(auto_trader.loop(trader_scan))
    yield
    for t in (task, live_task):
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass


def _paper_on():
    return os.getenv("FTRADE_PAPER_LOOP", "true").strip().lower() != "false"


LIVE_OPTIMIZER_SYMBOLS = 12


def feed_engine(items, regime):
    """Hand the live Binance TR scan to the learning engine / agents (no paper orders)."""
    analyses = {x["symbol"]: x for x in items if x.get("reason") != "scan_error"}
    engine.last_analysis = analyses
    engine.last_votes = {name: sum(1 for a in analyses.values() if name in (a.get("strategies") or {}))
                         for name in brain.STRATEGIES}
    engine.last_scan_failures = [f"{x['symbol']}: {x.get('detail', '')}" for x in items
                                 if x.get("reason") == "scan_error"]
    engine.regime = regime or "neutral"
    engine.store.update_state(last_cycle=time.time(), regime=engine.regime)


async def live_optimize():
    """Walk-forward optimizer on Binance TR TRY candles (never the global Binance API: HTTP 418)."""
    if engine.optimizing:
        raise HTTPException(status_code=409, detail="Optimizasyon zaten çalışıyor")
    engine.optimizing = True
    try:
        symbols = sorted(engine.last_analysis, key=lambda s: engine.last_analysis[s].get("closed_candles", 0),
                         reverse=True)[:LIVE_OPTIMIZER_SYMBOLS]
        if not symbols:
            raise HTTPException(status_code=409, detail="Önce canlı bot bir tarama yapmalı")
        datasets = []
        for symbol in symbols:
            try:
                rows = await binance_tr_klines(symbol, "15m", 500)
            except Exception:
                continue
            now_ms = int(time.time() * 1000)
            bars = [[r["open_time"], float(r["open"]), float(r["high"]), float(r["low"]),
                     float(r["close"]), float(r["volume"]), r["close_time"]]
                    for r in rows if r["close_time"] < now_ms]
            if bars:
                datasets.append(bars)
        return await asyncio.to_thread(engine.optimize_on, datasets)
    finally:
        engine.optimizing = False


async def live_learning_loop():
    while True:
        await asyncio.sleep(300)
        if engine.last_analysis and engine.optimize_due() and not engine.optimizing:
            try:
                await live_optimize()
            except Exception as exc:
                engine.store.set_error(f"optimizer: {getattr(exc, 'detail', exc)}")


def _binance_tr_market_type(meta):
    try:
        return int(meta.get("type", 1))
    except (TypeError, ValueError):
        return None


def _rank_try_markets(markets, ticker_rows):
    turnover = {}
    for row in ticker_rows:
        symbol = str(row.get("symbol", "")).upper()
        try:
            turnover[symbol] = float(row.get("quoteVolume", 0) or 0)
        except (TypeError, ValueError):
            turnover[symbol] = 0.0
    return sorted(
        markets,
        key=lambda meta: (
            turnover.get(str(meta.get("symbol", "")).replace("_", "").upper(), 0.0),
            str(meta.get("symbol", "")),
        ),
        reverse=True,
    )


app = FastAPI(title="F-TRADE", version="2.1.0",
              description="Binance TR Spot integration with 100 TRY budget guard and paper trading.",
              lifespan=lifespan)
# Render's free plan counts every byte sent out (5 GB/month, used up 2026-12-17): gzip JSON responses.
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.get("/health")
async def health():
    return {"status": "ok", "app": "F-TRADE", "version": app.version, "mode": "paper-plus-binance-tr",
            "binance_tr_configured": binance_tr_configured(), "live_trading_enabled": binance_tr_live_enabled(), "automatic_execution": auto_trader.enabled()}



@app.get("/binance-tr/status")
async def binance_tr_status():
    return await binance_tr_preflight()


@app.get("/binance-tr/orders/{symbol}")
async def binance_tr_orders(symbol: str, limit: int = 20):
    """Read-only order history of one TRY pair (who bought what, when)."""
    from app.binance_tr import all_orders
    data = await all_orders(symbol.upper(), -1, limit)
    rows = data.get("list", data) if isinstance(data, dict) else data
    return {"symbol": symbol.upper(), "items": rows}


@app.get("/binance-tr/account")
async def binance_tr_account_endpoint():
    return await binance_tr_account()


@app.get("/binance-tr/klines/{symbol}")
async def binance_tr_market_klines(symbol: str, interval: str = "15m", limit: int = 120):
    return {"exchange": "Binance TR", "symbol": symbol.upper(),
            "interval": interval, "items": await binance_tr_klines(symbol.upper(), interval, limit)}


@app.get("/binance-tr/try-symbols")
async def binance_tr_try_symbols():
    items = await binance_tr_symbols()
    result = []
    for item in items:
        if item.get("quoteAsset") != "TRY" or not item.get("spotTradingEnable", False):
            continue
        filters = {f.get("filterType"): f for f in item.get("filters", [])}
        result.append({"symbol": item.get("symbol"),
                       "min_notional_try": (filters.get("NOTIONAL") or {}).get("minNotional"),
                       "spot_enabled": True, "filters": item.get("filters", [])})
    return {"exchange": "Binance TR", "quote_asset": "TRY", "items": result}


@app.get("/trader/config")
async def trader_config():
    return {"exchange": "Binance TR", "market": "Spot", "budget_try": str(binance_tr_budget()),
            "max_order_try": str(try_risk.SLOT_TRY), "reserve_try": "10.00",
            "max_open_positions": try_risk.MAX_OPEN_POSITIONS, "live_trading_enabled": binance_tr_live_enabled(),
            "automatic_execution": False, "risk_engine_ready": True,
            "durable_state_ready": True, "state_backend": "local_sqlite",
            "order_reconciliation_ready": False, "oco_monitoring_ready": False,
            "execution_blockers": [
                "Borsa emir sonucu, gerçekleşen miktar ve komisyon mutabakatı tamamlanmadı.",
                "OCO çıkış emri izleme ve stop-limit gerçekleşmeme yönetimi tamamlanmadı."
            ],
            "reason": "Risk planı hazır; otomatik gerçek emirler kalıcı kayıt ve emir mutabakatı tamamlanana kadar kilitli."}



@app.get("/trader/readiness")
async def trader_readiness():
    """Explicit fail-closed readiness report; this endpoint never submits orders."""
    state = try_store.initialize()
    risk = try_store.snapshot()
    return {
        "ready_for_live_automation": False,
        "live_order_submission_available": False,
        "live_trading_enabled": binance_tr_live_enabled(),
        "durable_state_ready": bool(state.get("ok")),
        "state_backend": state.get("backend"),
        "state_path": state.get("path"),
        "order_reconciliation_ready": False,
        "oco_monitoring_ready": False,
        "daily_risk_state": risk,
        "budget_try": str(binance_tr_budget()),
        "max_order_try": str(try_risk.SLOT_TRY),
        "reserve_try": "10.00",
        "blockers": [
            "Borsa emir sonucu, gerçekleşen miktar ve komisyon mutabakatı tamamlanmadı.",
            "OCO emirlerinin durum takibi ve stop-limit kaçırma yönetimi tamamlanmadı."
        ],
        "message": "Yerel SQLite risk defteri hazır; canlı emirler mutabakat ve OCO takibi tamamlanana kadar kilitli."
    }

PROBE_URLS = [
    "https://api.binance.me/api/v3/ping",
    "https://www.binance.tr/open/v1/market/depth?symbol=BTC_TRY&limit=5",
    "https://www.binance.tr/open/v1/market/trades?symbol=BTC_TRY&limit=5",
    "https://www.binance.tr/open/v1/market/agg-trades?symbol=BTC_TRY&limit=5",
    "https://min-api.cryptocompare.com/data/v2/histominute?fsym=BTC&tsym=TRY&limit=3&aggregate=15",
    "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=try",
    "https://www.okx.com/api/v5/market/candles?instId=BTC-TRY&bar=15m&limit=3",
    "https://api.btcturk.com/api/v2/ticker?pairSymbol=BTCTRY",
    "https://graph-api.btcturk.com/v1/klines/history?symbol=BTCTRY&resolution=15&from=0&to=9999999999",
]


@app.get("/binance-tr/probe")
async def binance_tr_probe():
    """Which public price sources answer from this server (status + first bytes, no secrets)."""
    out = []
    async with httpx.AsyncClient(timeout=12) as client:
        for url in PROBE_URLS:
            try:
                r = await client.get(url)
                out.append({"url": url, "status": r.status_code, "body": r.text[:160]})
            except Exception as exc:
                out.append({"url": url, "error": type(exc).__name__})
    return out


@app.get("/trader/auto/status")
async def trader_auto_status():
    """Live auto-trader state, last decisions and risk ledger (no secrets)."""
    return auto_trader.status()


@app.get("/trader/pnl")
async def trader_pnl():
    """Daily / weekly / monthly P&L of the real account from stored value snapshots."""
    return await equity.summary()


@app.get("/trader/trades")
async def trader_trades(limit: int = 50):
    """Real-account round trips: coin, quantity, buy / sell price and P/L (read-only)."""
    return await trade_history.trades(limit)


@app.get("/trader/preflight")
async def trader_preflight():
    return await binance_tr_preflight()

@app.get("/trader/dry-run")
async def trader_dry_run():
    """Build a bounded TRY Spot proposal without ever placing an order."""
    if not binance_tr_configured():
        raise HTTPException(status_code=503, detail="Önce Binance TR API anahtarı yapılandırılmalı")
    scan = await trader_scan()
    wallet = await binance_tr_account()
    free_try = next((x["free"] for x in wallet["balances"] if x["asset"] == "TRY"), "0")
    risk_state = try_store.snapshot()
    plan = try_risk.make_plan(scan.get("items", []), free_try, binance_tr_budget(), risk_state=risk_state)
    return {
        **plan,
        "account_can_trade": wallet.get("can_trade", False),
        "market_regime": scan.get("market_regime"),
        "symbols_checked": scan.get("symbols_checked", 0),
        "live_trading_enabled": binance_tr_live_enabled(),
        "automatic_execution": False,
    }

@app.get("/trader/orders/{intent_id}/reconcile")
async def trader_reconcile_order(intent_id: str):
    """Read-only exchange reconciliation by the persisted Binance TR clientId."""
    from app import try_orders
    intent = try_orders.get_intent(intent_id)
    if not intent:
        raise HTTPException(status_code=404, detail="Emir kaydı bulunamadı")
    if intent["status"] not in {"SUBMITTING", "UNKNOWN", "ACKNOWLEDGED", "PARTIAL", "FILLED", "EXIT_PENDING"}:
        raise HTTPException(status_code=409, detail="Bu emir durumu mutabakata uygun değil")
    try:
        exchange = await binance_tr_order_detail_by_client_id(intent["client_order_id"])
    except HTTPException as exc:
        # A failed/ambiguous query must never trigger a replacement order.
        raise HTTPException(status_code=502, detail="Borsa emri doğrulanamadı; yeni emir GÖNDERİLMEDİ") from exc
    status_code = int(exchange.get("status", -2))
    mapping = {0: "ACKNOWLEDGED", 1: "PARTIAL", 2: "FILLED", 3: "CANCELED", 5: "REJECTED", 6: "CANCELED"}
    new_status = mapping.get(status_code)
    if not new_status:
        return {"reconciled": False, "intent": intent, "exchange": exchange,
                "message": "Borsa emri hâlâ belirsiz; tekrar emir gönderilmedi."}
    order_id = str(exchange.get("orderId") or intent.get("exchange_order_id") or "")
    fills = []
    if order_id and Decimal(str(exchange.get("executedQty", "0") or "0")) > 0:
        trade_payload = await binance_tr_order_trades(intent["symbol"], order_id)
        fills = trade_payload.get("list", []) if isinstance(trade_payload, dict) else trade_payload
    executed = str(exchange.get("executedQty", "0"))
    quote = str(exchange.get("executedQuoteQty", "0"))
    import json as _json
    commissions = [{"commission": x.get("commission"), "asset": x.get("commissionAsset"),
                    "trade_id": x.get("tradeId")} for x in fills]
    current = try_orders.get_intent(intent_id)
    if current["status"] != new_status:
        try:
            current = try_orders.transition(
                intent_id, new_status, exchange_order_id=order_id or None,
                executed_qty=executed, quote_qty=quote,
                exchange_status=str(status_code), commission_json=_json.dumps(commissions),
                error=None)
        except ValueError:
            return {"reconciled": False, "intent": current, "exchange": exchange,
                    "fills": fills, "message": "Durum geçişi güvenli değil; kayıt kilitli bırakıldı."}
    return {"reconciled": True, "intent": current, "exchange": exchange,
            "fills": fills, "commission_details": commissions,
            "message": "Borsa emir durumu ve gerçekleşen işlemler okundu; yeni emir gönderilmedi."}


SCAN_PAIRS = int(os.getenv("BINANCE_TR_SCAN_PAIRS", "30") or 30)   # most liquid TRY pairs per scan


@app.get("/trader/scan")
async def trader_scan():
    """Read-only live-market scan: applies the existing strategy brain to TRY Spot pairs."""
    if not binance_tr_configured():
        raise HTTPException(status_code=503, detail="Önce Binance TR API anahtarı yapılandırılmalı")
    try:
        catalog = await binance_tr_symbols()
        eligible = []
        for meta in catalog:
            if (meta.get("quoteAsset") != "TRY" or _binance_tr_market_type(meta) != 1
                    or not meta.get("spotTradingEnable", False)):
                continue
            filters = {f.get("filterType"): f for f in meta.get("filters", [])}
            notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
            try:
                minimum = float(notional.get("minNotional", notional.get("minNotionalValue", 0)) or 0)
            except (TypeError, ValueError):
                minimum = 0
            if minimum >= float(try_risk.SLOT_TRY):
                continue
            eligible.append(meta)
        # Prefer liquid markets when ticker turnover data is available.
        try:
            from app.binance_tr import public_get
            ticker_payload = await public_get(["https://data-api.binance.vision/api/v3/ticker/24hr",
                                               "https://api.binance.me/api/v3/ticker/24hr"])
            ticker_rows = ticker_payload.get("data", ticker_payload) if isinstance(ticker_payload, dict) else ticker_payload
            eligible = _rank_try_markets(eligible, ticker_rows)
        except Exception:
            eligible.sort(key=lambda m: str(m.get("symbol", "")))
        eligible = eligible[:SCAN_PAIRS]
        btc_meta = next((x for x in catalog if x.get("baseAsset") == "BTC"
                         and x.get("quoteAsset") == "TRY" and _binance_tr_market_type(x) == 1), None)
        btc_rows = await binance_tr_klines(btc_meta["symbol"], "15m", 300) if btc_meta else []
        now_ms = int(time.time() * 1000)

        def candles(rows):
            return [[r["open_time"], float(r["open"]), float(r["high"]),
                     float(r["low"]), float(r["close"]), float(r["volume"]),
                     r["close_time"]] for r in rows if r["close_time"] < now_ms]

        btc = candles(btc_rows)
        regime = brain.market_regime(btc)
        btc_features = brain.features(btc) if len(btc) >= brain.MIN_HISTORY else None
        btc_roc = btc_features["roc36"][-1] if btc_features else None

        semaphore = asyncio.Semaphore(4)
        async def inspect(meta):
            async with semaphore:
                symbol = meta["symbol"]
                try:
                    rows = await binance_tr_klines(symbol, "15m", 300)
                    bars = candles(rows)
                    result = brain.evaluate(
                        bars, {name: 1.0 for name in brain.STRATEGIES},
                        dict(brain.DEFAULT_PARAMS), regime=regime, btc_roc36=btc_roc
                    )
                    return {
                        "symbol": symbol, "signal": result.get("signal", "WAIT"),
                        "score": result.get("score", 0), "threshold": result.get("threshold"),
                        "price_try": result.get("price"), "atr_try": result.get("atr"), "rsi": result.get("rsi"),
                        "volume_ratio": result.get("volume_ratio"),
                        "reason": result.get("reason"), "strategies": result.get("strategies", {}),
                        "closed_candles": len(bars), "min_notional_try": (
                            {f.get("filterType"): f for f in meta.get("filters", [])}
                            .get("NOTIONAL", {}).get("minNotional")
                        ),
                    }
                except Exception as exc:
                    return {"symbol": symbol, "signal": "WAIT",
                            "reason": "scan_error", "detail": str(exc)[:160]}
        results = await asyncio.gather(*(inspect(meta) for meta in eligible))
        results.sort(key=lambda x: (x.get("signal") == "BUY", x.get("score", 0)), reverse=True)
        if not _paper_on():
            feed_engine(results, regime)
        return {
            "mode": "read_only_scan", "exchange": "Binance TR", "interval": "15m",
            "market_regime": regime, "symbols_checked": len(results),
            "buy_candidates": sum(x.get("signal") == "BUY" for x in results),
            "live_trading_enabled": binance_tr_live_enabled(), "automatic_execution": False,
            "live_order_submission_available": False,
            "budget_try": str(binance_tr_budget()), "items": results,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"TRY parite taraması başarısız: {str(exc)[:200]}") from exc


@app.get("/market/ticker/{symbol}")
async def ticker(symbol: str):
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        raise HTTPException(status_code=400, detail="Unsupported symbol")
    # Reuse the Binance kline feed already validated by the paper engine.
    async with httpx.AsyncClient(timeout=20) as client:
        rows = await engine.candles(client, symbol)
    if not rows:
        raise HTTPException(status_code=502, detail="Binance candle feed returned no data")
    return {"symbol": symbol, "price": rows[-1][4], "source": "Binance Spot klines"}



@app.get("/market/prices")
async def position_prices(symbols: str):
    requested = list(dict.fromkeys(
        item.strip().upper() for item in symbols.split(",")
        if re.fullmatch(r"[A-Z0-9]{2,20}USDT", item.strip().upper())
    ))
    if not requested:
        return {"source": "Binance Spot ticker price", "items": []}
    if len(requested) > 20:
        raise HTTPException(status_code=400, detail="En fazla 20 parite sorgulanabilir")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbols": json.dumps(requested)}
            )
            response.raise_for_status()
            rows = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance anlık fiyatları alınamadı") from exc
    return {
        "source": "Binance Spot ticker price",
        "items": [{"symbol": row["symbol"], "price": float(row["price"])}
                  for row in rows if row.get("symbol") in requested]
    }


@app.get("/market/top")
async def top_market():
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            ranked = await top_volume_symbols(client, 100)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance 24 saatlik piyasa verisi alınamadı") from exc
    return {"source": "Binance Spot 24h quote volume", "count": len(ranked), "items": ranked}

@app.get("/paper/config")
async def paper_config():
    return {"initial_balance_usdt": 1000, "strategy": "adaptive_ensemble",
            "strategies": list(brain.STRATEGIES), "params": engine.store.params(),
            "symbols": "dynamic_top_100_by_24h_quote_volume", "scan_interval_seconds": 60,
            "optimize_interval_seconds": 6 * 3600, "interval": INTERVAL,
            "live_trading_enabled": False}


@app.get("/paper/status")
async def paper_status():
    return engine.status()


@app.post("/paper/auto/start")
async def start_paper_auto():
    engine.store.set_enabled(True)
    # Run one market cycle immediately; do not wait for the background loop's next tick.
    try:
        await engine.cycle()
    except Exception as exc:
        engine.store.set_error(exc)
        raise HTTPException(status_code=502, detail=f"İlk simülasyon döngüsü başarısız: {str(exc)[:240]}") from exc
    return {"status": "started", "mode": "paper-only",
            "live_trading_enabled": False, "paper": engine.status()}


@app.post("/paper/auto/stop")
async def stop_paper_auto():
    engine.store.set_enabled(False)
    return {"status": "stopped", "mode": "paper-only",
            "live_trading_enabled": False}


@app.post("/paper/run-once")
async def run_paper_once():
    try:
        await engine.cycle()
    except Exception as exc:
        engine.store.set_error(exc)
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    return {"status": "completed", "paper": engine.status()}


@app.get("/paper/equity")
async def paper_equity(limit: int = 288):
    return {"points": engine.store.equity_curve(max(2, min(limit, 4032)))}


@app.post("/paper/reset")
async def paper_reset():
    """New 1,000 USDT virtual wallet; learned strategy knowledge is preserved."""
    async with engine.lock:
        engine.store.reset_account()
    return {"status": "reset", "paper": engine.status(), "learning_preserved": True}


@app.get("/learning/status")
async def learning_status():
    return engine.learning()


@app.post("/learning/optimize")
async def learning_optimize():
    if engine.optimizing:
        raise HTTPException(status_code=409, detail="Optimizasyon zaten çalışıyor")
    try:
        report = await (engine.optimize() if _paper_on() else live_optimize())
    except HTTPException:
        raise
    except Exception as exc:
        engine.store.set_error(f"optimizer: {exc}")
        raise HTTPException(status_code=502, detail=f"Optimizasyon başarısız: {str(exc)[:240]}") from exc
    return {"status": "completed", "report": report, "learning": engine.learning()}


@app.get("/agents/status")
async def agents_status():
    # Reuse the engine's most recent scan; the UI must not trigger another 100 Binance
    # kline requests every time it refreshes.
    market = engine.last_analysis
    org = engine.organization()
    params = engine.store.params()
    live = not _paper_on()
    if live:
        st = auto_trader.status()
        cands = org["candidates"]
        if not st.get("enabled"):
            org["ceo"] = {**org["ceo"], "state": "BEKLEMEDE", "detail": "Canlı bot kapalı"}
        elif cands:
            org["ceo"] = {**org["ceo"], "state": "ALIM ARIYOR",
                          "detail": f"{len(cands)} onaylı aday: " + ", ".join(c.removesuffix("TRY") for c in cands[:4])}
        else:
            org["ceo"] = {**org["ceo"], "state": "İZLİYOR",
                          "detail": "Binance TR canlı bot · eşiği geçen fırsat yok; zorla işlem açılmaz"}
    # Flat list kept for app versions before 1.6.0.
    agents = [org["ceo"], *org["managers"],
              {"id": "scanner", "name": "SCANNER", "state": "WATCHING" if market else "WAITING",
               "detail": f"{len(market)} parite tarandı; {len(org['candidates'])} onaylı alım adayı"},
              ({"id": "executor", "name": "CANLI EXECUTOR", "state": "BINANCE TR",
                "detail": "Gerçek emirler canlı bot tarafından (100 TL bütçe)"} if live else
               {"id": "executor", "name": "PAPER EXECUTOR", "state": "PAPER ONLY",
                "detail": "Sanal emir; gerçek Binance emri yok"})]
    diagnostics = {
        symbol: {
            "signal": analysis.get("signal", "WAIT"),
            "score": analysis.get("score", 0),
            "out_of": analysis.get("threshold", params["threshold"]),
            "reason": analysis.get("reason", "no_signal"),
            "rsi": analysis.get("rsi"),
            "volume_ratio": analysis.get("volume_ratio"),
        }
        for symbol, analysis in sorted(market.items(), key=lambda kv: kv[1].get("score", 0),
                                       reverse=True)[:12]
    }
    return {
        "mode": "live-binance-tr" if live else "paper-only",
        "live_trading_enabled": live and binance_tr_live_enabled(),
        "ceo": org["ceo"], "managers": org["managers"], "bots": org["bots"],
        "decisions": org["decisions"],
        "agents": agents,
        "candidates": org["candidates"],
        "diagnostics": diagnostics,
        "scan_universe": SCAN_PAIRS if live else 100, "scan_interval_seconds": auto_trader.TICK_SECONDS if live else 60,
        "scan_failures": engine.last_scan_failures[:20],
        "signal_policy": "CEO buys only when the weighted bot vote clears the learned threshold "
                         "(raised in weak markets), the Risk Müdürü approves size/exposure and "
                         "the pair is in an uptrend; max 5 open positions"
    }


@app.get("/market/spreads")
async def market_spreads():
    return {"source": "Binance / Bybit / Coinbase public tickers", **(engine.spreads or {})}


@app.get("/dex/status")
async def dex_status():
    return engine.dex.status()


@app.post("/dex/start")
async def dex_start():
    state = engine.dex.store.state()
    if state["cancelled"]:
        raise HTTPException(status_code=409, detail="DEX radarı iptal edildi: " + (state["cancel_reason"] or ""))
    engine.dex.store.update(enabled=1)
    try:
        await engine.dex.cycle()
    except Exception as exc:
        engine.dex.store.update(last_error=str(exc)[:300])
    return {"status": "started", "dex": engine.dex.status()}


@app.post("/dex/stop")
async def dex_stop():
    engine.dex.store.update(enabled=0)
    return {"status": "stopped", "dex": engine.dex.status()}


@app.post("/dex/reset")
async def dex_reset():
    """Owner-only re-arm after a cancellation: fresh 1,000 USDT virtual DEX wallet, stopped."""
    async with engine.dex.lock:
        engine.dex.store.reset()
    return {"status": "reset", "dex": engine.dex.status()}


PROJECT_DIR = Path(__file__).resolve().parent.parent
# Fixed command line: wait for the HTTP response to leave, then rerun the Termux launcher,
# which installs dependencies, stops the old server and starts the new one.
RESTART_COMMAND = ["bash", "-c", "sleep 2; exec bash scripts/start-termux.sh"]


def _git(*args):
    return subprocess.run(["git", *args], cwd=PROJECT_DIR, capture_output=True, text=True, timeout=120)


@app.post("/system/update")
async def system_update():
    """Pull the latest code from the configured origin and restart this local server."""
    if not (PROJECT_DIR / ".git").exists():
        raise HTTPException(status_code=409, detail="Sunucu klasörü bir git deposu değil")
    before = (await asyncio.to_thread(_git, "rev-parse", "--short", "HEAD")).stdout.strip()
    pulled = await asyncio.to_thread(_git, "pull", "--ff-only")
    if pulled.returncode != 0:
        raise HTTPException(status_code=502,
                            detail="git pull başarısız: " + (pulled.stderr or pulled.stdout).strip()[-240:])
    after = (await asyncio.to_thread(_git, "rev-parse", "--short", "HEAD")).stdout.strip()
    updated = before != after
    restarting = False
    if updated and (PROJECT_DIR / "scripts" / "start-termux.sh").exists():
        log = open(PROJECT_DIR / "ftrade-update.log", "ab")
        subprocess.Popen(RESTART_COMMAND, cwd=PROJECT_DIR, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        restarting = True
    summary = f"{before} → {after}, yeniden başlatılıyor" if updated else f"zaten güncel ({after})"
    return {"status": "ok", "updated": updated, "before": before, "after": after,
            "restarting": restarting, "summary": summary}


@app.get("/")
async def root():
    return {"name": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False,
            "message": "Multi-factor paper engine available."}

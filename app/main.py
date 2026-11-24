import asyncio
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from app.paper import auto_loop, engine, SYMBOLS, analyze, top_volume_symbols


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Respect the persisted user start/stop choice across server restarts.
    task = asyncio.create_task(auto_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="F-TRADE", version="0.3.0",
              description="Research and paper trading only. Live orders disabled.",
              lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "app": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False}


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
    return {"initial_balance_usdt": 1000, "strategy": "balanced_multi_factor",
            "symbols": "dynamic_top_21_by_24h_quote_volume", "scan_interval_seconds": 60,
            "interval": "5m", "live_trading_enabled": False}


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


@app.get("/agents/status")
async def agents_status():
    # Transparent strategy modules based only on Binance spot market data.
    failures = []
    async with httpx.AsyncClient(timeout=25) as client:
        try:
            ranked = await top_volume_symbols(client, 100)
            symbols = [item["symbol"] for item in ranked] or list(SYMBOLS)
        except Exception as exc:
            failures.append(str(exc)[:160])
            symbols = list(SYMBOLS)
        semaphore = asyncio.Semaphore(12)
        results = await asyncio.gather(*(engine.candles_limited(client, symbol, semaphore) for symbol in symbols), return_exceptions=True)
    market = {}
    for symbol, rows in zip(symbols, results):
        if isinstance(rows, Exception):
            failures.append(f"{symbol}: {str(rows)[:100]}")
        elif rows:
            market[symbol] = analyze(rows)
    ready = len(market)
    candidates = [s for s, a in market.items() if a.get("signal") == "BUY"]
    state = engine.store.state()
    status = engine.status()
    risk = status["risk"]
    agents = [
        {"id":"scanner","name":"SCANNER","state":"WATCHING" if ready else "WAITING","detail":f"{ready}/100 parite tarandı; {len(candidates)} aday"},
        {"id":"integrity","name":"MARKET CHECK","state":"PASS" if ready == len(symbols) else "PARTIAL","detail":"Binance Spot verisi ve mum geçmişi kontrolü"},
        {"id":"signals","name":"SIGNAL ANALYST","state":"ACTIVE" if ready else "WAITING","detail":"EMA, MACD, RSI, ATR ve hacim teyidi"},
        {"id":"momentum","name":"MOMENTUM","state":"ACTIVE" if ready else "WAITING","detail":"Trend ve momentum göstergeleri"},
        {"id":"volume","name":"VOLUME RADAR","state":"ACTIVE" if ready else "WAITING","detail":"5 dakikalık hacim oranı; zincir üstü cüzdan takibi yok"},
        {"id":"sizer","name":"RISK SIZER","state":"ACTIVE","detail":f"İşlem riski %{risk['risk_per_trade']*100:.2f}; en fazla {risk['max_positions']} pozisyon"},
        {"id":"executor","name":"PAPER EXECUTOR","state":"PAPER ONLY","detail":"Sanal emirler; gerçek Binance emirleri kapalı"},
        {"id":"equity","name":"EQUITY / LOGGER","state":"ACTIVE","detail":f"Sanal nakit {status['cash_usdt']:.2f} USDT; son döngü {state['last_cycle']}"}
    ]
    # Per-pair diagnostics make WAIT decisions transparent in the Android app.
    diagnostics = {
        symbol: {
            "signal": analysis.get("signal", "WAIT"),
            "score": analysis.get("score", 0),
            "out_of": 7,
            "reason": analysis.get("reason", "no_signal"),
            "rsi": analysis.get("rsi"),
            "volume_ratio": analysis.get("volume_ratio"),
        }
        for symbol, analysis in market.items()
    }
    return {
        "mode": "paper-only",
        "live_trading_enabled": False,
        "agents": agents,
        "signals": market,
        "candidates": candidates,
        "diagnostics": diagnostics,
        "scan_universe": 100, "scan_interval_seconds": 60, "scan_failures": failures,\n        "signal_policy": "BUY requires score >= 6/7 and bullish EMA50/200 regime; no forced trades"
    }

@app.get("/")
async def root():
    return {"name": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False,
            "message": "Multi-factor paper engine available."}

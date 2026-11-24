import asyncio
import json
import re
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from app.paper import auto_loop, engine, SYMBOLS, analyze, top_volume_symbols
from app.agents.router import router as ai_agents_router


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

app.include_router(ai_agents_router)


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
    # Reuse the engine's most recent 100-pair scan; the UI must not trigger
    # another 100 Binance kline requests every time it refreshes.
    market = engine.last_analysis
    failures = engine.last_scan_failures
    ready = len(market)
    candidates = [s for s, a in market.items() if a.get("signal") == "BUY"]
    state = engine.store.state()
    status = engine.status()
    risk = status["risk"]
    agents = [
        {"id":"scanner","name":"SCANNER","state":"WATCHING" if ready else "WAITING","detail":f"{ready}/100 parite son döngüde tarandı; {len(candidates)} alım adayı"},
        {"id":"integrity","name":"MARKET CHECK","state":"PASS" if ready == 100 else "PARTIAL","detail":"Binance Spot verisi ve mum geçmişi kontrolü"},
        {"id":"signals","name":"SIGNAL ANALYST","state":"ACTIVE" if ready else "WAITING","detail":"EMA, MACD, RSI, ATR ve hacim teyidi"},
        {"id":"momentum","name":"MOMENTUM","state":"ACTIVE" if ready else "WAITING","detail":"Trend ve momentum göstergeleri"},
        {"id":"volume","name":"VOLUME RADAR","state":"ACTIVE" if ready else "WAITING","detail":"5 dakikalık hacim oranı; zincir üstü cüzdan takibi yok"},
        {"id":"sizer","name":"RISK SIZER","state":"ACTIVE","detail":f"İşlem riski %{risk['risk_per_trade']*100:.2f}; en fazla {risk['max_positions']} pozisyon"},
        {"id":"executor","name":"PAPER EXECUTOR","state":"PAPER ONLY","detail":"Sanal emirler; gerçek Binance emirleri kapalı"},
        {"id":"equity","name":"EQUITY / LOGGER","state":"ACTIVE","detail":f"Sanal nakit {status['cash_usdt']:.2f} USDT; son döngü {state['last_cycle']}"}
    ]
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
        "scan_universe": 100, "scan_interval_seconds": 60,
        "scan_failures": failures,
        "signal_policy": "TEMPORARY: BUY requires score >= 2/7 and bullish EMA50/200 regime; max 5 open positions; no forced trades"
    }

@app.get("/")
async def root():
    return {"name": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False,
            "message": "Multi-factor paper engine available."}

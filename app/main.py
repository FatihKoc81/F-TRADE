import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from app.market import get_ticker
from app.paper import auto_loop, engine


@asynccontextmanager
async def lifespan(app: FastAPI):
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
    return await get_ticker(symbol.upper())


@app.get("/paper/config")
async def paper_config():
    return {"initial_balance_usdt": 1000, "strategy": "balanced_multi_factor",
            "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"],
            "interval": "5m", "live_trading_enabled": False}


@app.get("/paper/status")
async def paper_status():
    return engine.status()


@app.post("/paper/auto/start")
async def start_paper_auto():
    engine.store.set_enabled(True)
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


@app.get("/")
async def root():
    return {"name": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False,
            "message": "Multi-factor paper engine available."}

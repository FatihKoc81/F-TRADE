import asyncio
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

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


app = FastAPI(
    title="F-TRADE",
    version="0.2.0",
    description="Paper trading only; no live order execution.",
    lifespan=lifespan,
)


class PaperConfig(BaseModel):
    initial_balance_usdt: float = Field(default=1000, gt=0)
    strategy: Literal["balanced"] = "balanced"
    fee_rate: float = Field(default=0.001, ge=0, le=0.02)
    slippage_bps: float = Field(default=5, ge=0, le=500)


@app.get("/health")
async def health():
    return {"status": "ok", "app": "F-TRADE", "mode": "paper-only"}


@app.get("/market/ticker/{symbol}")
async def ticker(symbol: str):
    return await get_ticker(symbol.upper())


@app.get("/paper/config")
async def paper_config():
    return PaperConfig().model_dump()


@app.get("/paper/status")
async def paper_status():
    return engine.status()


@app.post("/paper/auto/start")
async def start_paper_auto():
    engine.enabled = True
    return {"status": "started", "mode": "paper-only", "live_trading_enabled": False}


@app.post("/paper/auto/stop")
async def stop_paper_auto():
    engine.enabled = False
    return {"status": "stopped", "mode": "paper-only", "live_trading_enabled": False}


@app.post("/paper/run-once")
async def run_paper_once():
    try:
        await engine.cycle()
    except Exception as exc:
        engine.last_error = str(exc)[:300]
        return {"status": "error", "detail": engine.last_error}
    return {"status": "completed", "paper": engine.status()}


@app.get("/")
async def root():
    return {
        "name": "F-TRADE",
        "mode": "paper-only",
        "live_trading_enabled": False,
        "message": "F-TRADE paper trading engine is ready."
    }

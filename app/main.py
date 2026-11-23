from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field
from app.market import get_ticker

app = FastAPI(title="F-TRADE", version="0.1.0", description="Paper trading only; no live order execution.")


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


@app.get("/")
async def root():
    return {
        "name": "F-TRADE",
        "mode": "paper-only",
        "live_trading_enabled": False,
        "message": "F-TRADE foundation is running."
    }

import re
from fastapi import APIRouter, HTTPException

from app.agents.client import AIUnavailable
from app.agents.team import review_symbol
from app.paper import engine

router = APIRouter(prefix="/agents/ai", tags=["AI analyst agents"])


@router.get("/status")
async def ai_agents_status():
    import os
    enabled = os.getenv("FTRADE_AI_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    configured = bool(os.getenv("OPENROUTER_API_KEY", "").strip())
    return {
        "enabled": enabled,
        "provider": "OpenRouter",
        "api_key_configured": configured,
        "free_only_enforced": True,
        "default_model": os.getenv("FTRADE_AI_MODEL", "openrouter/free"),
        "agents": ["TREND ANALYST", "MOMENTUM ANALYST", "STRATEGY REVIEWER",
                   "RISK SKEPTIC", "CONSENSUS REVIEWER"],
        "automatic_trading_integration": False,
        "mode": "paper-only"
    }


@router.post("/analyze/{symbol}")
async def analyze_with_agents(symbol: str):
    symbol = symbol.upper()
    if not re.fullmatch(r"[A-Z0-9]{2,20}USDT", symbol):
        raise HTTPException(status_code=400, detail="Geçersiz USDT paritesi")
    snapshot = engine.last_analysis.get(symbol)
    if not snapshot:
        raise HTTPException(status_code=404, detail="Önce bir paper tarama döngüsü çalıştırın; bu parite için analiz verisi yok.")
    try:
        return await review_symbol(symbol, snapshot)
    except AIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

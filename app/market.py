import re
import httpx
from fastapi import HTTPException

BASE_URL = "https://api.binance.com"


async def get_ticker(symbol: str) -> dict:
    if not re.fullmatch(r"[A-Z0-9]{5,20}", symbol):
        raise HTTPException(status_code=400, detail="Invalid symbol")
    url = f"{BASE_URL}/api/v3/ticker/price"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(url, params={"symbol": symbol})
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=404, detail="Ticker unavailable") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Market data service unavailable") from exc
    return {"symbol": data["symbol"], "price": float(data["price"]), "source": "Binance public API"}

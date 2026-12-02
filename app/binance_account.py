"""Read-only Binance Spot account access.

Credentials are supplied only through server environment variables. This module
intentionally exposes no order placement, withdrawal, or transfer operations.
"""
import hashlib
import hmac
import os
import time
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

BASE_URL = "https://api.binance.com"


def credentials_configured() -> bool:
    return bool(os.getenv("BINANCE_API_KEY", "").strip() and
                os.getenv("BINANCE_API_SECRET", "").strip())


async def account_snapshot() -> dict:
    api_key = os.getenv("BINANCE_API_KEY", "").strip()
    api_secret = os.getenv("BINANCE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        raise HTTPException(status_code=503, detail="Binance API anahtarı sunucuda yapılandırılmamış")

    # Keep the signed request small and short-lived. Never log the key or signature.
    params = {"recvWindow": 5000, "timestamp": int(time.time() * 1000)}
    query = urlencode(params)
    signature = hmac.new(api_secret.encode("utf-8"), query.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    url = f"{BASE_URL}/api/v3/account?{query}&signature={signature}"
    headers = {"X-MBX-APIKEY": api_key}

    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(url, headers=headers)
            if response.status_code in (401, 403):
                raise HTTPException(status_code=502, detail="Binance API anahtarı reddedildi; izinleri kontrol edin")
            response.raise_for_status()
            data = response.json()
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        # Do not expose signed URLs, request headers, or exchange internals.
        raise HTTPException(status_code=502, detail="Binance hesap bilgisi alınamadı; API izinlerini ve saat senkronunu kontrol edin") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance bağlantısı kurulamadı") from exc

    balances = []
    for row in data.get("balances", []):
        free = float(row.get("free", 0) or 0)
        locked = float(row.get("locked", 0) or 0)
        if free > 0 or locked > 0:
            balances.append({"asset": row["asset"], "free": free, "locked": locked,
                             "total": free + locked})
    balances.sort(key=lambda item: item["asset"])
    return {
        "connected": True,
        "account_type": "SPOT",
        "permissions": {
            "read": bool(data.get("canTrade") is not None),
            "trading_enabled_on_key": bool(data.get("canTrade", False)),
            "withdrawals_enabled_on_key": bool(data.get("canWithdraw", False)),
            "deposits_enabled_on_key": bool(data.get("canDeposit", False)),
        },
        "balances": balances,
        "warning": "Bu sürüm salt-okunur hesap görüntüler; emir, transfer ve para çekme uç noktaları bulunmaz."
    }

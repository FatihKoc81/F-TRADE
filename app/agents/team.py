import asyncio
import json
import re

from app.agents.client import AIUnavailable, complete


AGENTS = [
    {
        "id": "trend",
        "name": "TREND ANALYST",
        "role": "TREND",
        "prompt": "Sen trend uzmanısın. Yalnızca verilen Binance mum göstergelerini değerlendir. Trendin yönünü ve gücünü tartış."
    },
    {
        "id": "momentum",
        "name": "MOMENTUM ANALYST",
        "role": "MOMENTUM",
        "prompt": "Sen momentum uzmanısın. RSI, MACD ve hacim verilerini değerlendir; aşırı alım/satım ve momentum kaybı risklerini belirt."
    },
    {
        "id": "strategy",
        "name": "STRATEGY REVIEWER",
        "role": "STRATEGY",
        "prompt": "Sen bağımsız strateji denetçisisin. Verilen teknik sinyalin gerekçelerini ve zayıf noktalarını incele."
    },
    {
        "id": "risk",
        "name": "RISK SKEPTIC",
        "role": "RISK",
        "prompt": "Sen şüpheci risk analistisin. Volatilite, stop mesafesi, belirsizlik ve olumsuz senaryolara odaklan. Gerektiğinde açıkça karşı çık."
    },
    {
        "id": "decision",
        "name": "CONSENSUS REVIEWER",
        "role": "CONSENSUS",
        "prompt": "Sen son bağımsız incelemecisin. Yalnızca sunulan verilerden hareketle diğer uzman bakışlarının yerine geçmeden dengeli bir değerlendirme yap."
    },
]


def _parse(content: str) -> dict:
    text = content.strip()
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text, flags=re.I)
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    return {"bias": "UNCERTAIN", "confidence": 0, "rationale": text[:1200],
            "concerns": ["Model yanıtı JSON biçiminde değil"], "invalidation": "Belirsizlik giderilmeden karar verme"}


async def _run_agent(agent: dict, symbol: str, snapshot: dict) -> dict:
    system = (
        agent["prompt"] +
        " Yatırım tavsiyesi veya emir verme. Haber, zincir üstü veri ya da verilmeyen indikatörleri uydurma. "
        "Yalnızca JSON döndür: {bias: BULLISH|BEARISH|NEUTRAL|UNCERTAIN, confidence: 0-100, "
        "rationale: kısa metin, concerns: metin dizisi, invalidation: kısa metin}. "
        "Güven düşükse UNCERTAIN seç."
    )
    try:
        result = await complete(agent["role"], system, {"symbol": symbol, "technical_snapshot": snapshot})
        parsed = _parse(result["content"])
        bias = str(parsed.get("bias", "UNCERTAIN")).upper()
        if bias not in {"BULLISH", "BEARISH", "NEUTRAL", "UNCERTAIN"}:
            bias = "UNCERTAIN"
        try:
            confidence = max(0, min(100, int(parsed.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0
        concerns = parsed.get("concerns", [])
        if not isinstance(concerns, list):
            concerns = [str(concerns)]
        return {
            "id": agent["id"], "name": agent["name"], "state": "COMPLETED",
            "model": result["model"], "bias": bias, "confidence": confidence,
            "rationale": str(parsed.get("rationale", ""))[:1200],
            "concerns": [str(x)[:240] for x in concerns[:5]],
            "invalidation": str(parsed.get("invalidation", ""))[:400],
        }
    except AIUnavailable as exc:
        return {"id": agent["id"], "name": agent["name"], "state": "UNAVAILABLE", "error": str(exc)}
    except Exception as exc:
        return {"id": agent["id"], "name": agent["name"], "state": "ERROR",
                "error": f"{type(exc).__name__}: {str(exc)[:180]}"}


async def review_symbol(symbol: str, snapshot: dict) -> dict:
    # Five bounded, on-demand calls; never run automatically for every scanned pair.
    results = await asyncio.gather(*(_run_agent(agent, symbol, snapshot) for agent in AGENTS))
    completed = [item for item in results if item.get("state") == "COMPLETED"]
    bullish = sum(item["bias"] == "BULLISH" for item in completed)
    bearish = sum(item["bias"] == "BEARISH" for item in completed)
    neutral = sum(item["bias"] in {"NEUTRAL", "UNCERTAIN"} for item in completed)
    if len(completed) < 3:
        consensus = "INSUFFICIENT_RESPONSES"
    elif bullish >= 3 and bullish > bearish:
        consensus = "BULLISH_LEAN"
    elif bearish >= 3 and bearish > bullish:
        consensus = "BEARISH_LEAN"
    else:
        consensus = "MIXED"
    return {
        "symbol": symbol, "agents": results,
        "summary": {"completed": len(completed), "unavailable": len(results) - len(completed),
                    "bullish": bullish, "bearish": bearish, "neutral_or_uncertain": neutral,
                    "consensus": consensus},
        "execution_authorized": False,
        "note": "Bu çıktı yalnızca araştırma amaçlıdır; paper işlem motorunun emir kararını değiştirmez ve gerçek emir göndermez."
    }

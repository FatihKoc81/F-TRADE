import os
import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class AIUnavailable(RuntimeError):
    pass


def _free_model(role: str) -> str:
    # Enforce free routing in code: paid model IDs are rejected before any request.
    env_key = f"FTRADE_AGENT_{role.upper()}_MODEL"
    model = os.getenv(env_key, os.getenv("FTRADE_AI_MODEL", "openrouter/free")).strip()
    if model != "openrouter/free" and not model.endswith(":free"):
        raise AIUnavailable(f"{env_key} yalnızca openrouter/free veya :free model kabul eder")
    return model


async def complete(role: str, system_prompt: str, user_payload: dict) -> dict:
    if os.getenv("FTRADE_AI_ENABLED", "false").lower() not in {"1", "true", "yes", "on"}:
        raise AIUnavailable("F-TRADE AI ajanları kapalı. FTRADE_AI_ENABLED=true ayarlayın.")
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise AIUnavailable("OPENROUTER_API_KEY sunucu ortamında tanımlı değil.")

    model = _free_model(role)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "F-TRADE Analyst Agents",
    }
    body = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 450,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": __import__("json").dumps(user_payload, ensure_ascii=False)},
        ],
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=10.0)) as client:
        response = await client.post(OPENROUTER_URL, headers=headers, json=body)
        if response.status_code == 429:
            raise AIUnavailable("OpenRouter ücretsiz model kotası dolu veya sağlayıcı sınırı aşıldı.")
        response.raise_for_status()
        data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIUnavailable("Model yanıtı beklenen biçimde değil.") from exc
    if isinstance(content, list):
        content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return {"model": data.get("model", model), "content": str(content or "").strip()}

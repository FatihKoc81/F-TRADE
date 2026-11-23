# F-TRADE

AI-assisted cryptocurrency paper-trading platform. This repository is independent of APEX.

## Safety-first first release
- Public Binance market data only.
- Paper orders only; no exchange account connection and no live order endpoints.
- No Binance API key, secret, password, or SMS code required.
- Simulated wallet, fees, slippage, stop-loss/take-profit and trade journal.
- OpenAI integration is optional and must not be used to authorize or submit trades.

## Run locally
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/health

## Configuration
Copy `.env.example` to `.env`. Never commit secrets. The app does not need an OpenAI key for market data or paper trading. If enabled later, the key is read only from the server environment.

## Initial scope
1. Binance public ticker/candlestick data.
2. Configurable virtual wallet.
3. Deterministic strategy signals (EMA 9/21 and RSI 14).
4. Simulated execution with configurable fees and slippage.
5. Risk limits and persistent paper-trade journal.

Real-money trading is intentionally absent from this release.

# F-TRADE

AI-assisted cryptocurrency paper-trading platform. This repository is independent of APEX.

## Safety-first first release
- Public Binance market data only.
- Paper orders only; no exchange account connection and no live order endpoints.
- No Binance API key, secret, password, or SMS code required.
- Simulated wallet, fees, slippage, stop-loss/take-profit and trade journal.
- OpenAI integration is optional and must not be used to authorize or submit trades.

## Run on Android with Termux
After pulling the latest changes in `~/F-TRADE`, start the local API with one command:

```bash
cd ~/F-TRADE
bash scripts/start-termux.sh
```

The launcher installs the pinned dependencies, checks Python syntax, starts Uvicorn on
`127.0.0.1:8000`, and verifies `/health`. If startup fails, it prints the last 80 lines
from `ftrade.log`. Keep Termux available while using the Android app.

## Run locally
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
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

## Optional multi-agent AI review (free-only)
The AI analyst team is opt-in and does not control paper orders or connect to a live exchange.
It adds five on-demand specialist reviews: trend, momentum, strategy, risk, and consensus.

Set these server environment variables (never commit the API key):
- `FTRADE_AI_ENABLED=true`
- `OPENROUTER_API_KEY=<your key>`
- `FTRADE_AI_MODEL=openrouter/free`

The model client rejects paid model IDs. You may override a specialist model only with
`openrouter/free` or a model ID ending in `:free`. OpenRouter free-model quotas apply.

After a paper scan has populated the symbol analysis, call:
- `GET /agents/ai/status` to check configuration
- `POST /agents/ai/analyze/BTCUSDT` to request a five-agent review

The five model calls are on-demand only; they are not made for every symbol in the
background scan. Results are advisory, do not change the deterministic strategy, and
cannot submit exchange orders. Live trading remains disabled.

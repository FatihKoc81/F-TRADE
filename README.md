# F-TRADE

AI-assisted cryptocurrency paper-trading platform. This repository is independent of APEX.

## Local-only mode
The Android app only uses the local Termux API at loopback for server features. The former remote account screen is explicitly disabled and has no background polling or cloud fallback. Public market data can still work over the internet; unavailable data is shown as unknown. Phone-local preferences from prior releases are not deleted. The backend no longer starts the real-money trader and ignores obsolete live-execution flags. Existing exchange balances and orders are not modified.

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

## How the engine thinks (v1.5.0)
Every 60 seconds the engine (`app/paper.py`, brain in `app/brain.py`):
1. Ranks Binance Spot USDT pairs by 24h volume and loads the last 249 closed 15m candles of the top 100.
2. Reads the market regime from BTC (EMA50/200). In `risk_off` the entry threshold rises by 0.3 and size halves.
3. Lets four strategies vote with a conviction 0..1: **trend** (EMA20/50/200 + rising MACD + RSI 50–70),
   **breakout** (close above the 20-bar high on ≥1.5x volume), **pullback** (RSI turning up from <36 inside an
   uptrend) and **squeeze** (Bollinger width in its lowest 20% then a close above the upper band).
4. Score = Σ conviction × learned weight. BUY only if score ≥ learned threshold, the pair is not in a
   downtrend, ATR is 0.15–3.5% and the target clears fees (≥1.2%). Two or more bots must agree (a lone bot needs 30% more score). Best scores are bought first.
5. Size = 0.6% of equity risk × confidence × risk multiplier, capped at 20% of equity; max 5 positions,
   1h re-entry cooldown after a loss.
6. Manages exits candle by candle using highs/lows: initial stop (k × ATR), target (R multiple), stop to
   break-even after +1R, chandelier trailing stop after +1.5R, time exit after 12h without progress,
   trend exit when the pair turns bearish.
7. Circuit breakers: −3% in a day pauses entries until the next UTC day; −10% from peak pauses 6h, then the
   peak is rebased and the risk multiplier restarts at 0.5 (it climbs 0.1 per win, falls 10% per loss).

### Command structure (v1.6.0)
- **GENEL MÜDÜR (CEO):** final buy decision; logs every decision with its reason (`/agents/status` → `decisions`).
- **PİYASA MÜDÜRÜ:** BTC regime + market breadth (share of the top 100 above EMA50). Weak breadth raises the
  entry threshold by 0.20.
- **STRATEJİ MÜDÜRÜ:** collects the weighted votes of 8 sub-agent bots: trend, breakout, pullback, squeeze,
  momentum, RSI-2 reversal, volume surge and EMA20 bounce.
- **RİSK MÜDÜRÜ:** sizing, 85% max exposure, vetoes coins up more than 30% in 24h, daily/drawdown halts.
- **YÜRÜTME MÜDÜRÜ:** stops, targets, break-even and trailing exits.
- **PERFORMANS MÜDÜRÜ:** benches a bot after ≥10 trades with weight ≤0.35 and reinstates it when its
  (backtest-inclusive) record recovers; runs the optimizer.
All agents are deterministic rules plus learned statistics; no language model takes trading decisions.

### Safety rules added in v1.7.0
- Every near-miss is logged with a reason ("REDDEDİLDİ · …"); the app shows the log terminal-style.
- Before a buy the Risk Müdürü walks the Binance order book (`/api/v3/depth`); estimated slippage above
  0.5% rejects the trade, otherwise the estimate is used as the fill price.
- Borsa radarı: BTC on Binance, Bybit and Coinbase (`/market/spreads`). The Coinbase premium nudges the
  entry threshold; cross-exchange arbitrage is not traded (spreads are below fees).
- Kill switch: equity at 50% of the 1,000 USDT start disables the engine.

### DEX radarı (paper only, `app/dex.py`)
Scans new Solana tokens from DexScreener (boosts + profiles), filters by liquidity ≥ $30k, age 10 min–24 h,
1h volume ≥ $50k, 5m buy pressure, price-change window and FDV, then requires a RugCheck pass (no mint or
freeze authority, LP ≥ 80% locked, no danger risks). Size ≤ 10% of the DEX wallet and ≤ 2% of the pool,
estimated price impact ≤ 2%. Exits: −15% stop, +40% target, trailing 12% after +20%, liquidity halving,
6 h. Separate virtual 1,000 USDT wallet; at 500 USDT it closes everything and cancels itself.
No wallet, private key or on-chain transaction exists. Endpoints: `/dex/status`, `POST /dex/start|stop|reset`.

### Self-improvement
- **Live learner:** every closed trade's net R multiple is credited to the strategies that voted for it.
  Weights = exp(1.2 × shrunk expectancy), bounded 0.25–2.5; 8 pseudo-trades at 0R stop early luck from
  dominating. Losing strategies lose influence automatically, winners gain it.
- **Walk-forward optimizer:** every 6 hours (or `POST /learning/optimize`) it downloads ~10 days of 15m
  candles for 20 pairs, grid-searches threshold × stop ATR × target R on the first 65%, and adopts the winner
  (half-way blend) only if it is also profitable on the unseen last 35% and beats the current settings there.
  Each adoption increments the "generation".
- `POST /paper/reset` gives a fresh 1,000 USDT wallet but keeps everything learned.

No strategy can guarantee profit. Results are simulated with 0.1% fee and 0.05% slippage per side.

## API
`/health`, `/paper/status`, `/paper/config`, `/paper/equity`, `POST /paper/auto/start|stop`,
`POST /paper/run-once`, `POST /paper/reset`, `/learning/status`, `POST /learning/optimize`,
`/agents/status`, `/market/top`, `/market/prices?symbols=`, `/market/ticker/{symbol}`.

Real-money trading is intentionally absent from this release.

## Updates
- **App:** every push to `main` that changes the app builds the signed APK and publishes it as the
  GitHub Release `v<versionName>`. In the app, ÖZET → GÜNCELLEME → "İNDİR VE KUR" downloads it and opens
  the installer. Bump `versionName`/`versionCode` in `app/build.gradle.kts` for every release.
- **Termux server:** "TERMUX SUNUCUSUNU GÜNCELLE" calls `POST /system/update`, which runs
  `git pull --ff-only` and restarts the server through `scripts/start-termux.sh`. A server older than
  1.5.2 lacks this endpoint; update it once by hand: `cd ~/F-TRADE && git pull && bash scripts/start-termux.sh`.

### Strategy and agent fixes (v1.8.0)
- **No longs while BTC is in `risk_off`** (EMA50 < EMA200 and close < EMA50): v1.7 only raised the threshold
  by 0.3 and kept buying altcoins into a falling market.
- **Relative strength:** a coin whose 9 h return (36 × 15m) lags BTC's is skipped (`weak_vs_btc`).
- **Fewer, larger moves:** the target must be ≥ 1.5% (was 1.2%, ~5× the 0.3% round-trip cost) and a losing
  symbol cannot be re-entered for 4 h (was 1 h).
- **Thin pairs dropped:** pairs with fewer than 5,000 trades in 24 h are skipped even inside the top 100.
- **Performans Müdürü really benches bots now:** a bot with ≥ 10 trades is benched while its shrunk
  expectancy is below −0.15R. The v1.7 rule (weight ≤ 0.35 ≈ −0.9R/trade) was unreachable with a −1R stop,
  so no bot was ever benched.
- App: the left card shows total equity (it showed cash next to the equity P/L), the candle decoration no
  longer covers the balance, current price is red when below the entry, "İşlem Sayısı" instead of
  "Son İşlem", the trade list title shows `listed / total`, and "Toplam Alım Hacmi" uses the server total.


## Binance Spot account connection (read-only, v1.9.0)
- Add `BINANCE_API_KEY` and `BINANCE_API_SECRET` to the backend service environment (never to the Android app, Git, or chat).
- Create the Binance API key with **Read** permission only. Keep **Spot & Margin Trading**, **Withdrawals**, and **Universal Transfer** disabled.
- If Binance offers IP access restrictions, enable them only after configuring the backend's stable outbound IP allowlist. Do not use an unrestricted key for a live trading-enabled account.
- Restart/redeploy the backend after setting both variables.
- Verify `/binance/status`, then `/binance/account` or `/binance/balances`.
- The backend signs the account request server-side. API secrets are never returned by any endpoint or written to logs.
- This release is account-read-only. There are deliberately no live order, transfer, or withdrawal endpoints. Real-money orders require a separate reviewed implementation and explicit user confirmation.


## Binance TR (TRY) integration — 100 TL capped mode
The previous Binance Global read-only prototype is superseded for this account by the Binance TR adapter.
- Base URL: `https://www.binance.tr`; signed account route: `GET /open/v1/account/spot`.
- Public symbol metadata: `GET /open/v1/common/symbols`; the backend reads each TRY market's current `NOTIONAL.minNotional` before considering an order.
- Signed order route is implemented internally as a guarded market BUY using `quoteOrderQty`. It refuses orders above the configured budget (hard ceiling 100 TRY), non-TRY quote assets, unsupported/non-Spot markets, insufficient free TRY, or account trade-disabled state.
- Optional read-only account/history queries can use credentials in the local backend environment only. Never paste credentials into chat, the Android app, or Git. Trading, withdrawals and transfers must remain disabled.
- The legacy budget guard is retained for compatibility. Real-money execution is disabled; old environment enable flags have no effect.
- Endpoints: `/binance-tr/status`, `/binance-tr/account`, `/binance-tr/try-symbols`, `/trader/config`, `/trader/preflight`.
- Live automation remains OFF in this branch, including when legacy environment flags are present.


### 100 TRY budget and minimum-order safety
Binance TR's published TRY market trading rules currently show a 10 TRY minimum order size. A 100 TRY budget is above the typical 10 TRY minimum, but the adapter must still reserve fees and exit liquidity. The adapter therefore refuses a market buy at the bare minimum rather than spending the entire wallet. Live order submission remains disabled in this branch.

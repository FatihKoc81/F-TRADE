import asyncio
import subprocess
from pathlib import Path
import json
import re
import httpx
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from app.paper import auto_loop, engine, SYMBOLS, top_volume_symbols
from app import brain


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Respect the persisted user start/stop choice across server restarts.
    task = asyncio.create_task(auto_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="F-TRADE", version="1.5.2",
              description="Research and paper trading only. Live orders disabled.",
              lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "app": "F-TRADE", "version": app.version, "mode": "paper-only",
            "live_trading_enabled": False}


@app.get("/market/ticker/{symbol}")
async def ticker(symbol: str):
    symbol = symbol.upper()
    if symbol not in SYMBOLS:
        raise HTTPException(status_code=400, detail="Unsupported symbol")
    # Reuse the Binance kline feed already validated by the paper engine.
    async with httpx.AsyncClient(timeout=20) as client:
        rows = await engine.candles(client, symbol)
    if not rows:
        raise HTTPException(status_code=502, detail="Binance candle feed returned no data")
    return {"symbol": symbol, "price": rows[-1][4], "source": "Binance Spot klines"}



@app.get("/market/prices")
async def position_prices(symbols: str):
    requested = list(dict.fromkeys(
        item.strip().upper() for item in symbols.split(",")
        if re.fullmatch(r"[A-Z0-9]{2,20}USDT", item.strip().upper())
    ))
    if not requested:
        return {"source": "Binance Spot ticker price", "items": []}
    if len(requested) > 20:
        raise HTTPException(status_code=400, detail="En fazla 20 parite sorgulanabilir")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbols": json.dumps(requested)}
            )
            response.raise_for_status()
            rows = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance anlık fiyatları alınamadı") from exc
    return {
        "source": "Binance Spot ticker price",
        "items": [{"symbol": row["symbol"], "price": float(row["price"])}
                  for row in rows if row.get("symbol") in requested]
    }


@app.get("/market/top")
async def top_market():
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            ranked = await top_volume_symbols(client, 100)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Binance 24 saatlik piyasa verisi alınamadı") from exc
    return {"source": "Binance Spot 24h quote volume", "count": len(ranked), "items": ranked}

@app.get("/paper/config")
async def paper_config():
    return {"initial_balance_usdt": 1000, "strategy": "adaptive_ensemble",
            "strategies": list(brain.STRATEGIES), "params": engine.store.params(),
            "symbols": "dynamic_top_100_by_24h_quote_volume", "scan_interval_seconds": 60,
            "optimize_interval_seconds": 6 * 3600, "interval": "5m",
            "live_trading_enabled": False}


@app.get("/paper/status")
async def paper_status():
    return engine.status()


@app.post("/paper/auto/start")
async def start_paper_auto():
    engine.store.set_enabled(True)
    # Run one market cycle immediately; do not wait for the background loop's next tick.
    try:
        await engine.cycle()
    except Exception as exc:
        engine.store.set_error(exc)
        raise HTTPException(status_code=502, detail=f"İlk simülasyon döngüsü başarısız: {str(exc)[:240]}") from exc
    return {"status": "started", "mode": "paper-only",
            "live_trading_enabled": False, "paper": engine.status()}


@app.post("/paper/auto/stop")
async def stop_paper_auto():
    engine.store.set_enabled(False)
    return {"status": "stopped", "mode": "paper-only",
            "live_trading_enabled": False}


@app.post("/paper/run-once")
async def run_paper_once():
    try:
        await engine.cycle()
    except Exception as exc:
        engine.store.set_error(exc)
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    return {"status": "completed", "paper": engine.status()}


@app.get("/paper/equity")
async def paper_equity(limit: int = 288):
    return {"points": engine.store.equity_curve(max(2, min(limit, 4032)))}


@app.post("/paper/reset")
async def paper_reset():
    """New 1,000 USDT virtual wallet; learned strategy knowledge is preserved."""
    async with engine.lock:
        engine.store.reset_account()
    return {"status": "reset", "paper": engine.status(), "learning_preserved": True}


@app.get("/learning/status")
async def learning_status():
    return engine.learning()


@app.post("/learning/optimize")
async def learning_optimize():
    if engine.optimizing:
        raise HTTPException(status_code=409, detail="Optimizasyon zaten çalışıyor")
    try:
        report = await engine.optimize()
    except Exception as exc:
        engine.store.set_error(f"optimizer: {exc}")
        raise HTTPException(status_code=502, detail=f"Optimizasyon başarısız: {str(exc)[:240]}") from exc
    return {"status": "completed", "report": report, "learning": engine.learning()}


@app.get("/agents/status")
async def agents_status():
    # Reuse the engine's most recent scan; the UI must not trigger another 100 Binance
    # kline requests every time it refreshes.
    market = engine.last_analysis
    failures = engine.last_scan_failures
    ready = len(market)
    candidates = sorted((s for s, a in market.items() if a.get("signal") == "BUY"),
                        key=lambda s: market[s].get("score", 0), reverse=True)
    status = engine.status()
    learning = engine.learning()
    risk = status["risk"]
    params = learning["params"]
    best = max(learning["strategies"], key=lambda s: s["weight"])
    regime_tr = {"risk_on": "Risk iştahı yüksek", "neutral": "Nötr",
                 "risk_off": "Riskten kaçış (BTC zayıf)"}.get(status["regime"], "Nötr")
    agents = [
        {"id": "scanner", "name": "SCANNER", "state": "WATCHING" if ready else "WAITING",
         "detail": f"{ready} parite tarandı; {len(candidates)} onaylı alım adayı"},
        {"id": "regime", "name": "PİYASA REJİMİ", "state": (status["regime"] or "neutral").upper(),
         "detail": f"{regime_tr}; BTC 5dk EMA50/200 yapısı"},
        {"id": "ensemble", "name": "STRATEJİ KONSEYİ", "state": "ACTIVE" if ready else "WAITING",
         "detail": f"4 strateji oylar; eşik {params['threshold']:.2f}"},
        {"id": "learner", "name": "ÖĞRENME MOTORU", "state": f"NESİL {learning['generation']}",
         "detail": f"En güçlü: {best['name']} (ağırlık {best['weight']:.2f})"},
        {"id": "optimizer", "name": "OPTİMİZER", "state": "RUNNING" if learning["optimizing"] else "IDLE",
         "detail": f"Stop {params['stop_atr']:.2f} ATR · hedef {params['tp_r']:.2f}R · 6 saatte bir"},
        {"id": "sizer", "name": "RISK SIZER", "state": "HALT" if status["halted"] else "ACTIVE",
         "detail": f"İşlem riski %{risk['risk_per_trade']*100:.2f} x {risk['risk_multiplier']:.2f}; en fazla {risk['max_positions']} pozisyon"},
        {"id": "executor", "name": "PAPER EXECUTOR", "state": "PAPER ONLY",
         "detail": "Sanal emir, iz süren stop; gerçek Binance emri yok"},
        {"id": "equity", "name": "EQUITY / LOGGER", "state": "ACTIVE",
         "detail": f"Portföy {status['equity_usdt']:.2f} USDT; P/L {status['total_pnl_pct']:+.2f}%"},
    ]
    diagnostics = {
        symbol: {
            "signal": analysis.get("signal", "WAIT"),
            "score": analysis.get("score", 0),
            "out_of": analysis.get("threshold", params["threshold"]),
            "reason": analysis.get("reason", "no_signal"),
            "rsi": analysis.get("rsi"),
            "volume_ratio": analysis.get("volume_ratio"),
        }
        for symbol, analysis in sorted(market.items(), key=lambda kv: kv[1].get("score", 0),
                                       reverse=True)[:12]
    }
    return {
        "mode": "paper-only",
        "live_trading_enabled": False,
        "agents": agents,
        "candidates": candidates,
        "diagnostics": diagnostics,
        "scan_universe": 100, "scan_interval_seconds": 60,
        "scan_failures": failures[:20],
        "signal_policy": "BUY requires weighted ensemble score >= learned threshold, bullish "
                         "EMA50/200 regime, fee-clearing target; max 5 open positions"
    }


PROJECT_DIR = Path(__file__).resolve().parent.parent
# Fixed command line: wait for the HTTP response to leave, then rerun the Termux launcher,
# which installs dependencies, stops the old server and starts the new one.
RESTART_COMMAND = ["bash", "-c", "sleep 2; exec bash scripts/start-termux.sh"]


def _git(*args):
    return subprocess.run(["git", *args], cwd=PROJECT_DIR, capture_output=True, text=True, timeout=120)


@app.post("/system/update")
async def system_update():
    """Pull the latest code from the configured origin and restart this local server."""
    if not (PROJECT_DIR / ".git").exists():
        raise HTTPException(status_code=409, detail="Sunucu klasörü bir git deposu değil")
    before = (await asyncio.to_thread(_git, "rev-parse", "--short", "HEAD")).stdout.strip()
    pulled = await asyncio.to_thread(_git, "pull", "--ff-only")
    if pulled.returncode != 0:
        raise HTTPException(status_code=502,
                            detail="git pull başarısız: " + (pulled.stderr or pulled.stdout).strip()[-240:])
    after = (await asyncio.to_thread(_git, "rev-parse", "--short", "HEAD")).stdout.strip()
    updated = before != after
    restarting = False
    if updated and (PROJECT_DIR / "scripts" / "start-termux.sh").exists():
        log = open(PROJECT_DIR / "ftrade-update.log", "ab")
        subprocess.Popen(RESTART_COMMAND, cwd=PROJECT_DIR, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        restarting = True
    summary = f"{before} → {after}, yeniden başlatılıyor" if updated else f"zaten güncel ({after})"
    return {"status": "ok", "updated": updated, "before": before, "after": after,
            "restarting": restarting, "summary": summary}


@app.get("/")
async def root():
    return {"name": "F-TRADE", "mode": "paper-only",
            "live_trading_enabled": False,
            "message": "Multi-factor paper engine available."}

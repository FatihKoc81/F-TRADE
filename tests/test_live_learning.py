import asyncio
import math
import time

from fastapi.testclient import TestClient

from app import main
from app.main import app
from app.paper import engine

client = TestClient(app)


def _items():
    return [
        {"symbol": "AVAXTRY", "signal": "BUY", "score": 1.4, "threshold": 0.9, "reason": "ok",
         "rsi": 55, "volume_ratio": 1.8, "strategies": {"trend": 0.6, "breakout": 0.8}, "closed_candles": 299},
        {"symbol": "ETHTRY", "signal": "WAIT", "score": 0.3, "threshold": 0.9, "reason": "no_signal",
         "rsi": 48, "volume_ratio": 0.9, "strategies": {"trend": 0.3}, "closed_candles": 299},
        {"symbol": "XTRY", "signal": "WAIT", "reason": "scan_error", "detail": "HTTP 500"},
    ]


def test_live_scan_feeds_agents_and_learning(monkeypatch):
    monkeypatch.setenv("FTRADE_PAPER_LOOP", "false")
    main.feed_engine(_items(), "risk_on")
    agents = client.get("/agents/status").json()
    assert agents["mode"] == "live-binance-tr"
    assert agents["candidates"] == ["AVAXTRY"]
    assert "AVAXTRY" in agents["diagnostics"] and "XTRY" not in agents["diagnostics"]
    assert agents["scan_failures"] == ["XTRY: HTTP 500"]
    assert any(a["name"] == "CANLI EXECUTOR" for a in agents["agents"])
    learning = client.get("/learning/status").json()
    votes = {s["name"]: s["votes_now"] for s in learning["strategies"]}
    assert votes["trend"] == 2 and votes["breakout"] == 1
    assert learning["regime"] == "risk_on"


def test_live_optimize_uses_binance_tr_candles(monkeypatch):
    monkeypatch.setenv("FTRADE_PAPER_LOOP", "false")
    main.feed_engine(_items(), "neutral")
    asked = []
    now = int(time.time() * 1000)

    async def fake_klines(symbol, interval, limit):
        asked.append((symbol, interval, limit))
        start = now - (limit + 1) * 900_000
        rows = []
        for i in range(limit):
            price = 100 + 10 * math.sin(i / 15) + i * 0.05
            rows.append({"open_time": start + i * 900_000, "open": price, "high": price * 1.01,
                         "low": price * 0.99, "close": price * 1.002, "volume": 1000 + (i % 7) * 50,
                         "close_time": start + (i + 1) * 900_000 - 1})
        return rows

    monkeypatch.setattr(main, "binance_tr_klines", fake_klines)
    before = len(engine.store.optimizer_runs(100))
    response = client.post("/learning/optimize")
    assert response.status_code == 200, response.text
    assert {s for s, _, _ in asked} == {"AVAXTRY", "ETHTRY"}
    assert all(i == "15m" and lim == 500 for _, i, lim in asked)
    assert len(engine.store.optimizer_runs(100)) == before + 1
    assert engine.optimizing is False


def test_live_optimize_needs_a_scan(monkeypatch):
    monkeypatch.setenv("FTRADE_PAPER_LOOP", "false")
    engine.last_analysis = {}
    assert client.post("/learning/optimize").status_code == 409

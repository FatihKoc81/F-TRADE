from fastapi.testclient import TestClient
from app.main import app
from app.paper import analyze, ema, rsi

client = TestClient(app)


def test_health_is_paper_only():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["mode"] == "paper-only"
    assert response.json()["live_trading_enabled"] is False
    # The Android app compares this with the minimum server version it needs.
    assert response.json()["version"] == "1.5.0"


def test_root_disables_live_trading():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["live_trading_enabled"] is False


def test_paper_config_has_adaptive_strategy():
    response = client.get("/paper/config")
    assert response.status_code == 200
    body = response.json()
    assert body["initial_balance_usdt"] == 1000
    assert body["strategy"] == "adaptive_ensemble"
    assert set(body["params"]) == {"threshold", "stop_atr", "tp_r"}


def test_status_reports_equity_breakdown():
    body = client.get("/paper/status").json()
    assert body["equity_usdt"] == body["cash_usdt"] + body["positions_value_usdt"]
    assert body["live_trading_enabled"] is False


def test_learning_and_agents_endpoints():
    learning = client.get("/learning/status").json()
    assert {s["name"] for s in learning["strategies"]} == {"trend", "breakout", "pullback", "squeeze"}
    agents = client.get("/agents/status").json()
    assert len(agents["agents"]) == 8
    assert agents["live_trading_enabled"] is False


def test_reset_and_equity_endpoints():
    response = client.post("/paper/reset")
    assert response.status_code == 200
    assert response.json()["paper"]["cash_usdt"] == 1000
    assert response.json()["learning_preserved"] is True
    assert client.get("/paper/equity").json()["points"] == []


def test_ema_and_rsi_are_bounded():
    values = [float(100 + i) for i in range(100)]
    assert ema(values, 20) > 0
    assert 0 <= rsi(values, 14) <= 100


def test_analyzer_waits_for_insufficient_history():
    assert analyze([])["signal"] == "WAIT"

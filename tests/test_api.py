from fastapi.testclient import TestClient
from app.main import app
from app.paper import analyze, ema, rsi

client = TestClient(app)


def test_health_is_paper_only():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["mode"] == "paper-only"
    assert response.json()["live_trading_enabled"] is False


def test_root_disables_live_trading():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["live_trading_enabled"] is False


def test_paper_config_has_risk_strategy():
    response = client.get("/paper/config")
    assert response.status_code == 200
    assert response.json()["initial_balance_usdt"] == 1000
    assert response.json()["strategy"] == "balanced_multi_factor"


def test_ema_and_rsi_are_bounded():
    values = [float(100 + i) for i in range(100)]
    assert ema(values, 20) > 0
    assert 0 <= rsi(values, 14) <= 100


def test_analyzer_waits_for_insufficient_history():
    assert analyze([])["signal"] == "WAIT"

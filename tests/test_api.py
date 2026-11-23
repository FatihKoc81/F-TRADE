from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_is_paper_only():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["mode"] == "paper-only"


def test_root_disables_live_trading():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["live_trading_enabled"] is False


def test_paper_config_has_positive_balance():
    response = client.get("/paper/config")
    assert response.status_code == 200
    assert response.json()["initial_balance_usdt"] > 0

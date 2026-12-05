from fastapi.testclient import TestClient
from app.main import app
from app.paper import analyze, ema, rsi

client = TestClient(app)


def test_health_is_paper_only():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["mode"] == "paper-plus-binance-tr"
    assert response.json()["live_trading_enabled"] is False
    # The Android app compares this with the minimum server version it needs.
    assert response.json()["version"] == "2.0.0"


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
    assert len(learning["strategies"]) == 8
    assert {"momentum", "reversal", "volume_surge", "ema_bounce"} <= {s["name"] for s in learning["strategies"]}
    agents = client.get("/agents/status").json()
    assert agents["ceo"]["name"] == "GENEL MÜDÜR (CEO)"
    assert {m["id"] for m in agents["managers"]} == {"market", "strategy", "risk", "execution", "performance"}
    assert len(agents["bots"]) == 8 and all("bot" in b for b in agents["bots"])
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


def test_system_update_pulls_and_restarts(monkeypatch):
    import subprocess
    from app import main
    heads = iter(["aaa111\n", "bbb222\n"])
    calls, spawned = [], []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        out = next(heads) if cmd[1] == "rev-parse" else "Fast-forward\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    monkeypatch.setattr(main.subprocess, "Popen", lambda cmd, **kw: spawned.append(cmd))
    monkeypatch.setattr(main, "PROJECT_DIR", main.PROJECT_DIR)
    body = client.post("/system/update").json()
    assert ["git", "pull", "--ff-only"] in calls
    assert body["updated"] is True and body["restarting"] is True
    assert spawned == [main.RESTART_COMMAND]


def test_system_update_reports_pull_failure(monkeypatch):
    import subprocess
    from app import main

    def fake_run(cmd, **kwargs):
        code = 1 if cmd[1] == "pull" else 0
        return subprocess.CompletedProcess(cmd, code, "abc\n", "conflict")

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    response = client.post("/system/update")
    assert response.status_code == 502
    assert "conflict" in response.json()["detail"]


def test_dex_endpoints_paper_only():
    body = client.get("/dex/status").json()
    assert body["mode"] == "paper-only" and body["rules"]["wallet"].startswith("yok")
    assert body["kill_at_usdt"] == body["start_usdt"] / 2
    assert client.post("/dex/stop").json()["status"] == "stopped"
    assert client.get("/market/spreads").status_code == 200



def test_binance_tr_budget_is_capped_at_one_hundred_try():
    body = client.get("/trader/config").json()
    assert body["exchange"] == "Binance TR"
    assert body["budget_try"] == "100"
    assert body["max_order_try"] == "18.00" and body["max_open_positions"] == 5
    assert body["reserve_try"] == "10.00"
    assert body["live_trading_enabled"] is False
    assert body["automatic_execution"] is False


def test_binance_tr_preflight_does_not_claim_connected_without_keys(monkeypatch):
    from app import binance_tr
    monkeypatch.delenv("BINANCE_TR_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_TR_API_SECRET", raising=False)
    body = client.get("/binance-tr/status").json()
    assert body["configured"] is False
    assert body["connected"] is False

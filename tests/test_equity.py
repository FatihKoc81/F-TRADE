from datetime import datetime

from app import equity


def ts(y, m, d, h=12):
    return datetime(y, m, d, h, tzinfo=equity.TR).timestamp()


def test_periods_use_first_value_inside_each_period():
    now = ts(2026, 12, 5, 18)          # Saturday
    pts = [(int(ts(2026, 11, 20)), 90.0), (int(ts(2026, 12, 1, 1)), 100.0),
           (int(ts(2026, 11, 30, 5)), 95.0), (int(ts(2026, 12, 5, 1)), 98.0)]
    p = equity.periods(pts, 99.0, now)
    assert p["day"]["pct"] == round(1 / 98 * 100, 2)
    assert p["week"]["pnl_try"] == 4.0 and p["week"]["pct"] == round(4 / 95 * 100, 2)   # Monday 30.11
    assert p["month"]["pct"] == -1.0 and p["month"]["partial"] is False


def test_partial_history_and_empty():
    now = ts(2026, 12, 5, 18)
    p = equity.periods([(int(ts(2026, 12, 4)), 100.0)], 102.0, now)
    assert p["month"] == {"pnl_try": 2.0, "pct": 2.0, "since": int(ts(2026, 12, 4)), "partial": True}
    assert p["day"]["pct"] == 2.0       # nothing today yet: last value before today is the base
    assert equity.periods([], 100.0, now)["day"] is None


def test_record_throttles_and_keeps(tmp_path, monkeypatch):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "x.sqlite3"))
    assert equity.record(100, now=1_000_000)
    assert not equity.record(101, now=1_000_100)
    assert equity.record(102, now=1_000_000 + equity.EVERY)
    assert equity.history() == [(1_000_000, 100.0), (1_000_000 + equity.EVERY, 102.0)]


def test_holdings_values_and_order(monkeypatch, tmp_path):
    import asyncio
    from decimal import Decimal
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "h.sqlite3"))
    async def account():
        return {"balances": [{"asset": "TRY", "total": "80.5", "locked": "0"},
                             {"asset": "ABC", "total": "2", "locked": "2"},
                             {"asset": "SHIB", "total": "0.52", "locked": "0"},
                             {"asset": "ZZZ", "total": "1", "locked": "0"}]}
    async def symbols():
        return [{"baseAsset": "ABC", "symbol": "ABC_TRY", "quoteAsset": "TRY"},
                {"baseAsset": "SHIB", "symbol": "SHIB_TRY", "quoteAsset": "TRY"}]
    async def last_price(sym):
        return Decimal("10") if sym == "ABC_TRY" else Decimal("0.0004")
    monkeypatch.setattr(equity.ex, "account", account)
    monkeypatch.setattr(equity.ex, "symbols", symbols)
    monkeypatch.setattr(equity.ex, "last_price", last_price)
    s = asyncio.run(equity.summary(now=1_000_000))
    assert [h["asset"] for h in s["holdings"]] == ["TRY", "ABC", "SHIB", "ZZZ"]
    assert s["holdings"][1]["value_try"] == "20.00" and s["holdings"][1]["locked"] == "2"
    assert s["holdings"][3]["value_try"] is None
    assert s["equity_try"] == "100.50"

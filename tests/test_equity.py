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

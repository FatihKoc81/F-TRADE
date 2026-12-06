import asyncio
from decimal import Decimal

import pytest

from app import auto_trader as at
from app import binance_tr as ex
from app import try_store

META = {"symbol": "ABC_TRY", "baseAsset": "ABC", "quoteAsset": "TRY", "spotTradingEnable": True,
        "ocoEnable": True, "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"},
                                       {"filterType": "NOTIONAL", "minNotional": "10"}]}


class Fake:
    def __init__(self, try_free="100", abc_free="0", abc_locked="0", price="10"):
        self.bal = {"TRY": [Decimal(try_free), Decimal(0)], "ABC": [Decimal(abc_free), Decimal(abc_locked)]}
        self.price = Decimal(price)
        self.calls = []

    async def symbols(self):
        return [META]

    async def account(self):
        return {"can_trade": True, "balances": [{"asset": a, "free": str(f), "locked": str(l)}
                                                for a, (f, l) in self.bal.items()]}

    async def klines(self, symbol, interval="15m", limit=120):
        return [{"close": str(self.price)}]

    async def market_buy(self, symbol, spend):
        self.calls.append(("buy", symbol, Decimal(spend)))
        self.bal["TRY"][0] -= Decimal(spend)
        self.bal[symbol.split("_")[0]][0] += (Decimal(spend) / self.price) * Decimal("0.999")
        return {"orderId": 7}

    async def market_sell(self, symbol, qty):
        self.calls.append(("sell", symbol, Decimal(qty)))
        return {"orderId": 8}

    async def oco_sell(self, symbol, qty, tp, stop, sl):
        self.calls.append(("oco", symbol, Decimal(qty), Decimal(tp), Decimal(stop), Decimal(sl)))
        self.bal[symbol.split("_")[0]][1] += Decimal(qty)
        self.bal[symbol.split("_")[0]][0] -= Decimal(qty)
        return {"orderListId": 9}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("FTRADE_TR_DB_PATH", str(tmp_path / "t.sqlite3"))
    f = Fake()
    for name in ("symbols", "account", "klines", "market_buy", "market_sell", "oco_sell"):
        monkeypatch.setattr(ex, name, getattr(f, name))

    async def no_sleep(_):
        return None
    monkeypatch.setattr(at.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(at, "SCAN_EVERY", 0)
    async def last_price(symbol):
        return f.price
    monkeypatch.setattr(ex, "last_price", last_price, raising=False)
    return f


def scan_with(signal="BUY"):
    async def scan():
        return {"market_regime": "risk_on", "items": [{
            "symbol": "ABC_TRY", "signal": signal, "score": 2.0, "threshold": 1.0,
            "price_try": "10", "atr_try": "0.1", "min_notional_try": "10"}]}
    return scan


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("BINANCE_TR_AUTO", raising=False)
    monkeypatch.setenv("BINANCE_TR_LIVE_TRADING", "true")
    assert at.enabled() is False
    monkeypatch.setenv("BINANCE_TR_AUTO", "true")
    monkeypatch.setenv("BINANCE_TR_LIVE_TRADING", "false")
    assert at.enabled() is False


def test_flat_buy_then_oco_protected(fake):
    res = asyncio.run(at.tick(scan_with()))
    assert res["action"] == "bought"
    buy = [c for c in fake.calls if c[0] == "buy"][0]
    assert Decimal("10") < buy[2] <= Decimal("90")
    oco = [c for c in fake.calls if c[0] == "oco"][0]
    _, _, qty, tp, stop, sl = oco
    assert sl < stop < Decimal("10") < tp
    assert try_store.open_position_row()["symbol"] == "ABC_TRY"
    # next tick: coin is locked in the OCO -> just hold, no new buy
    res2 = asyncio.run(at.tick(scan_with()))
    assert res2["action"] == "hold"
    assert len([c for c in fake.calls if c[0] == "buy"]) == 1


def test_no_signal_no_order(fake):
    res = asyncio.run(at.tick(scan_with("WAIT")))
    assert res["action"] == "wait"
    assert fake.calls == []


def test_unprotected_holding_gets_oco(fake):
    fake.bal["ABC"] = [Decimal("5"), Decimal("0")]
    res = asyncio.run(at.tick(scan_with()))
    assert res["action"] == "protect"
    assert [c[0] for c in fake.calls] == ["oco"]


def test_close_books_pnl(fake):
    asyncio.run(at.tick(scan_with()))
    # OCO stop filled: coin gone, TRY back with a loss
    fake.bal["ABC"] = [Decimal("0"), Decimal("0")]
    fake.bal["TRY"][0] += Decimal("30")
    res = asyncio.run(at.tick(scan_with("WAIT")))
    assert res["action"] == "wait"
    assert try_store.open_position_row() is None
    snap = try_store.snapshot()
    assert snap["trades_today"] == 1


def test_sub_lot_dust_is_ignored(fake):
    fake.price = Decimal("30000")
    fake.bal["ABC"] = [Decimal("0.004"), Decimal("0")]   # 120 TL but below the 0.01 lot step
    res = asyncio.run(at.tick(scan_with("WAIT")))
    assert res["action"] == "wait"


META2 = {**META, "symbol": "XYZ_TRY", "baseAsset": "XYZ"}


def test_holds_several_coins_and_buys_into_free_slot(fake, monkeypatch):
    async def symbols():
        return [META, META2]
    monkeypatch.setattr(ex, "symbols", symbols)
    fake.bal["XYZ"] = [Decimal("0"), Decimal("0")]

    def scan(sym):
        async def s():
            return {"items": [{"symbol": sym, "signal": "BUY", "score": 2.0, "threshold": 1.0,
                               "price_try": "10", "atr_try": "0.1", "min_notional_try": "10"}]}
        return s
    assert asyncio.run(at.tick(scan("ABC_TRY")))["action"] == "bought"
    # ABC is held and protected: a second coin is still bought
    assert asyncio.run(at.tick(scan("XYZ_TRY")))["action"] == "bought"
    buys = [c for c in fake.calls if c[0] == "buy"]
    assert [b[1] for b in buys] == ["ABC_TRY", "XYZ_TRY"] and all(b[2] <= Decimal("18") for b in buys)
    assert len(try_store.open_position_rows()) == 2
    # ABC already open: never bought twice
    assert asyncio.run(at.tick(scan("ABC_TRY")))["action"] == "hold"
    # ABC's OCO hit the target: closed with a profit, XYZ stays open
    fake.bal["ABC"] = [Decimal("0"), Decimal("0")]
    fake.price = Decimal("11")
    asyncio.run(at.tick(scan("XYZ_TRY")))
    assert [r["symbol"] for r in try_store.open_position_rows()] == ["XYZ_TRY"]
    assert try_store.snapshot()["daily_loss_try"] == "0"


def test_exit_estimate_sides():
    pos = {"quantity": "2", "entry": "10", "stop": "9", "target": "12"}
    assert at.exit_estimate(pos, Decimal("12.1")) > Decimal("3.9")
    assert at.exit_estimate(pos, Decimal("8.9")) < Decimal("-2")


def test_small_dust_is_bought_up_and_sold(fake):
    at._SWEPT.clear()
    fake.bal["ABC"] = [Decimal("0.5"), Decimal("0")]          # 5 TL at price 10: below the 10 TL minimum
    sold = []
    async def market_sell(symbol, qty):
        sold.append(Decimal(qty)); fake.bal["ABC"][0] -= Decimal(qty); return {"orderId": 8}
    at.ex.market_sell, old = market_sell, at.ex.market_sell
    try:
        res = asyncio.run(at.tick(scan_with("WAIT")))
    finally:
        at.ex.market_sell = old
    assert res["action"] == "sweep"
    buy = [c for c in fake.calls if c[0] == "buy"][0]
    assert Decimal("10.50") <= buy[2] <= Decimal("11")
    assert sold and sold[0] > Decimal("1.5") and fake.bal["ABC"][0] < Decimal("0.01")
    assert try_store.open_position_rows() == []
    # tried once per process: no second sweep
    fake.bal["ABC"] = [Decimal("0.5"), Decimal("0")]
    assert asyncio.run(at.tick(scan_with("WAIT")))["action"] == "wait"


def test_tiny_dust_below_two_try_is_left(fake):
    at._SWEPT.clear()
    fake.bal["ABC"] = [Decimal("0.01"), Decimal("0")]          # 0.10 TL
    assert asyncio.run(at.tick(scan_with("WAIT")))["action"] == "wait"
    assert fake.calls == []


def test_dust_that_is_not_a_whole_lot_step_is_left(fake, monkeypatch):
    at._SWEPT.clear()
    meta = {**META, "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.1", "minQty": "0.1"},
                                {"filterType": "MARKET_LOT_SIZE", "stepSize": "0", "minQty": "0"}]}
    async def symbols():
        return [meta]
    monkeypatch.setattr(ex, "symbols", symbols)
    fake.bal["ABC"] = [Decimal("0.38"), Decimal("0")]          # 3.8 TL, 0.08 can never be sold
    assert asyncio.run(at.tick(scan_with("WAIT")))["action"] == "wait"
    assert fake.calls == []


def test_failed_sale_blocks_coin_forever(fake, monkeypatch):
    async def bad_oco(*a, **k):
        raise RuntimeError("OCO reddedildi")
    monkeypatch.setattr(ex, "oco_sell", bad_oco)
    with pytest.raises(RuntimeError):
        asyncio.run(at.tick(scan_with()))
    assert "ABC_TRY" in try_store.blocked_symbols()
    fake.bal["ABC"] = [Decimal(0), Decimal(0)]
    fake.bal["TRY"] = [Decimal("100"), Decimal(0)]
    res = asyncio.run(at.tick(scan_with()))
    assert res["action"] == "wait"
    assert len([c for c in fake.calls if c[0] == "buy"]) == 1


def test_coin_with_huge_lot_step_is_not_bought(fake, monkeypatch):
    meta = {**META, "filters": [{"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1"},
                                {"filterType": "NOTIONAL", "minNotional": "10"}]}
    monkeypatch.setattr(ex, "symbols", lambda: _aw([meta]))
    res = asyncio.run(at.tick(scan_with()))
    assert res["action"] == "wait" and "alınmadı" in res["reason"]
    assert [c for c in fake.calls if c[0] == "buy"] == []


def test_manual_no_buy_list(fake, monkeypatch):
    monkeypatch.setenv("BINANCE_TR_NO_BUY", "abc")
    res = asyncio.run(at.tick(scan_with()))
    assert res["action"] == "wait"
    assert fake.calls == []


def test_sell_problem_checks():
    assert at.sell_problem(META, Decimal("18"), Decimal("10"), Decimal("9.5")) is None
    assert "minimum" in at.sell_problem(META, Decimal("10.2"), Decimal("10"), Decimal("9"))


async def _aw(v):
    return v


def test_unprotected_small_coin_with_tiny_remainder_is_swept(fake, monkeypatch):
    """EUL 2026-12-06: 0.23952 at 40 TL (9.6 TL), lot step 0.01 -> remainder 0.00952 (0.38 TL) may stay."""
    at._SWEPT.clear()
    fake.price = Decimal("40")
    fake.bal["ABC"] = [Decimal("0.23952"), Decimal("0")]
    sold = []
    async def market_sell(symbol, qty):
        sold.append(Decimal(qty)); fake.bal["ABC"][0] -= Decimal(qty); return {"orderId": 8}
    monkeypatch.setattr(ex, "market_sell", market_sell)
    res = asyncio.run(at.tick(scan_with("WAIT")))
    assert res["action"] == "sweep"
    assert sold[0] % Decimal("0.01") == 0 and sold[0] * 40 > Decimal("19")
    assert fake.bal["ABC"][0] * 40 < Decimal("0.5")

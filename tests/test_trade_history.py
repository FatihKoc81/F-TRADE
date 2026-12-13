from decimal import Decimal

from app.trade_history import pair


def test_fifo_pairs_buys_and_sells_with_pnl():
    orders = [
        {"side": 0, "executedQty": "10", "executedQuoteQty": "100", "createTime": 1_000_000},
        {"side": 1, "executedQty": "4", "executedPrice": "12", "createTime": 2_000_000},
        {"side": 0, "executedQty": "0", "executedQuoteQty": "0", "createTime": 2_500_000},
    ]
    rows = pair("ABC_TRY", orders, Decimal("11"))
    closed = [r for r in rows if not r["open"]]
    opened = [r for r in rows if r["open"]]
    assert closed[0]["symbol"] == "ABC" and closed[0]["qty"] == 4
    assert closed[0]["buy_price"] == 10 and closed[0]["sell_price"] == 12
    assert abs(closed[0]["pnl_try"] - (8 - 4 * 22 * 0.001)) < 1e-9
    assert opened[0]["qty"] == 6 and opened[0]["sell_price"] == 11
    assert opened[0]["pnl_try"] > 0


def test_open_lot_without_price_has_no_pnl():
    rows = pair("XYZTRY", [{"side": "BUY", "executedQty": "2", "executedPrice": "5", "time": 1}])
    assert rows[0]["open"] and rows[0]["pnl_try"] is None

"""F-TRADE strategy brain: indicators, strategy ensemble, live learner and optimizer.

Everything here is pure computation on candle lists, so it is deterministic and testable.
Candle row format (Binance kline, closed candles only):
    [open_time_ms, open, high, low, close, volume, close_time_ms]

Nothing in this module places orders. The paper engine (paper.py) consumes its signals.
"""
import math

FEE_RATE = 0.001
SLIPPAGE = 0.0005
MIN_HISTORY = 210
STRATEGIES = ("trend", "breakout", "pullback", "squeeze", "momentum", "reversal", "volume_surge", "ema_bounce")
STRATEGY_LABELS = {
    "trend": "Trend takibi (EMA20/50/200 + MACD)",
    "breakout": "Kırılım (20 mum zirvesi + hacim)",
    "pullback": "Geri çekilme (yükselen trendde RSI dönüşü)",
    "squeeze": "Sıkışma patlaması (Bollinger)",
    "momentum": "Momentum (1s ve 3s getiri ivmesi)",
    "reversal": "Aşırı satım dönüşü (RSI-2)",
    "volume_surge": "Hacim patlaması (3x hacim, güçlü kapanış)",
    "ema_bounce": "EMA20 sekmesi (trend içi destek)",
}
# Display names of the sub-agent bots in the command structure.
BOT_NAMES = {
    "trend": "TREND BOT", "breakout": "KIRILIM BOT", "pullback": "GERİ ÇEKİLME BOT",
    "squeeze": "SIKIŞMA BOT", "momentum": "MOMENTUM BOT", "reversal": "DÖNÜŞ BOT",
    "volume_surge": "HACİM BOT", "ema_bounce": "SEKME BOT",
}
DEFAULT_PARAMS = {"threshold": 0.9, "stop_atr": 2.2, "tp_r": 2.0}
PARAM_GRID = {
    "threshold": (0.7, 0.9, 1.1, 1.4),
    "stop_atr": (1.6, 2.2, 3.0),
    "tp_r": (1.5, 2.0, 3.0),
}
PRIOR_TRADES = 8          # Bayesian shrinkage: a strategy needs evidence to gain weight.
WEIGHT_MIN, WEIGHT_MAX = 0.25, 2.5
MAX_HOLD_BARS = 48        # 12 hours on 15m candles
MIN_TARGET_PCT = 0.015    # target must clear round-trip fees + slippage (~0.3%) five times
RISK_OFF_EXTRA = 0.3      # added to the threshold while BTC is in a downtrend
SOLO_FACTOR = 1.3         # a single bot needs 30% more score than a confluence of 2+ bots


def confirmed(n_bots, score, threshold):
    """Confluence rule: two or more bots agreeing, or one exceptionally strong bot."""
    return score >= threshold and (n_bots >= 2 or score >= threshold * SOLO_FACTOR)


# ---------------------------------------------------------------- indicator series
def ema_series(values, period):
    out = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    value = sum(values[:period]) / period
    out[period - 1] = value
    for i in range(period, len(values)):
        value = alpha * values[i] + (1 - alpha) * value
        out[i] = value
    return out


def rsi_series(values, period=14):
    """Wilder RSI."""
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        change = values[i] - values[i - 1]
        gains += max(change, 0)
        losses += max(-change, 0)
    avg_gain, avg_loss = gains / period, losses / period

    def value(g, l):
        return 100.0 if l == 0 else 100 - 100 / (1 + g / l)

    out[period] = value(avg_gain, avg_loss)
    for i in range(period + 1, len(values)):
        change = values[i] - values[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(change, 0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0)) / period
        out[i] = value(avg_gain, avg_loss)
    return out


def atr_series(candles, period=14):
    """Wilder ATR."""
    out = [None] * len(candles)
    if len(candles) <= period:
        return out
    trs = [candles[0][2] - candles[0][3]]
    for i in range(1, len(candles)):
        high, low, prev = candles[i][2], candles[i][3], candles[i - 1][4]
        trs.append(max(high - low, abs(high - prev), abs(low - prev)))
    value = sum(trs[1:period + 1]) / period
    out[period] = value
    for i in range(period + 1, len(candles)):
        value = (value * (period - 1) + trs[i]) / period
        out[i] = value
    return out


def macd_hist_series(values):
    fast, slow = ema_series(values, 12), ema_series(values, 26)
    line = [f - s if f is not None and s is not None else None for f, s in zip(fast, slow)]
    start = next((i for i, x in enumerate(line) if x is not None), None)
    out = [None] * len(values)
    if start is None:
        return out
    signal = ema_series(line[start:], 9)
    for j, sig in enumerate(signal):
        if sig is not None:
            out[start + j] = line[start + j] - sig
    return out


def rolling_std(values, period):
    out = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        mean = sum(window) / period
        out[i] = (math.sqrt(sum((x - mean) ** 2 for x in window) / period), mean)
    return out


def features(candles):
    """Indicator series for a candle list. Index i uses only data up to and including bar i."""
    closes = [c[4] for c in candles]
    highs = [c[2] for c in candles]
    volumes = [c[5] for c in candles]
    n = len(candles)
    bands = rolling_std(closes, 20)
    width = [None] * n
    for i, b in enumerate(bands):
        if b and b[1]:
            width[i] = 4 * b[0] / b[1]
    donchian = [None] * n
    vol_ratio = [None] * n
    for i in range(20, n):
        donchian[i] = max(highs[i - 20:i])
        avg = sum(volumes[i - 20:i]) / 20
        vol_ratio[i] = volumes[i] / avg if avg else 0.0
    return {
        "close": closes, "open": [c[1] for c in candles], "high": highs,
        "low": [c[3] for c in candles],
        "ema20": ema_series(closes, 20), "ema50": ema_series(closes, 50),
        "ema200": ema_series(closes, 200), "rsi": rsi_series(closes, 14),
        "atr": atr_series(candles, 14), "macd": macd_hist_series(closes),
        "bands": bands, "width": width, "donchian": donchian, "vol_ratio": vol_ratio,
        "rsi2": rsi_series(closes, 2),
        "roc12": [closes[i] / closes[i - 12] - 1 if i >= 12 and closes[i - 12] else None for i in range(n)],
        "roc36": [closes[i] / closes[i - 36] - 1 if i >= 36 and closes[i - 36] else None for i in range(n)],
    }


# ---------------------------------------------------------------- strategies
def _ready(f, i):
    keys = ("ema20", "ema50", "ema200", "rsi", "atr", "macd", "bands", "donchian", "vol_ratio")
    return i >= MIN_HISTORY - 1 and i >= 1 and all(f[k][i] is not None for k in keys) \
        and f["rsi"][i - 1] is not None and f["macd"][i - 1] is not None


def strategy_convictions(f, i):
    """Conviction 0..1 per strategy at bar i (0 = not firing)."""
    if not _ready(f, i):
        return {s: 0.0 for s in STRATEGIES}
    c, o = f["close"][i], f["open"][i]
    e20, e50, e200 = f["ema20"][i], f["ema50"][i], f["ema200"][i]
    rsi, rsi_prev = f["rsi"][i], f["rsi"][i - 1]
    mh, mh_prev = f["macd"][i], f["macd"][i - 1]
    vr = f["vol_ratio"][i]
    uptrend = e50 > e200
    out = {s: 0.0 for s in STRATEGIES}

    if uptrend and e20 > e50 and c > e20 and mh > 0 and mh > mh_prev and 50 <= rsi <= 70:
        conviction = 0.6
        if vr >= 1.2:
            conviction += 0.2
        e50_back = f["ema50"][i - 5]
        if e50_back is not None and e50 > e50_back:
            conviction += 0.2
        out["trend"] = min(conviction, 1.0)

    if uptrend and c > f["donchian"][i] and vr >= 1.5 and rsi < 78:
        out["breakout"] = min(1.0, 0.55 + (vr - 1.5) * 0.25)

    if uptrend and c > e200 and rsi_prev < 36 and rsi > rsi_prev and c > o:
        lower_prev = f["bands"][i - 1]
        conviction = 0.7
        if lower_prev and f["low"][i - 1] <= lower_prev[1] - 2 * lower_prev[0]:
            conviction = 1.0
        out["pullback"] = conviction

    window = [w for w in f["width"][i - 100:i] if w is not None]
    if uptrend and len(window) >= 50 and f["width"][i - 1] is not None:
        ordered = sorted(window)
        low_cut = ordered[len(ordered) // 5]
        upper = f["bands"][i][1] + 2 * f["bands"][i][0]
        if f["width"][i - 1] <= low_cut and c > upper and mh > 0:
            out["squeeze"] = 0.85

    roc12, roc36 = f["roc12"][i], f["roc36"][i]
    if (uptrend and roc12 is not None and roc36 is not None and roc12 >= 0.012 and roc36 >= 0.025
            and c > e20 > e50 and 55 <= rsi <= 75 and vr >= 1.0):
        out["momentum"] = min(1.0, 0.6 + (0.2 if roc12 >= 0.02 else 0) + (0.2 if vr >= 1.5 else 0))

    rsi2_prev = f["rsi2"][i - 1]
    if uptrend and c > e200 and rsi2_prev is not None and rsi2_prev < 8 and c > o:
        out["reversal"] = 0.9 if rsi < 40 else 0.7

    h, l = f["high"][i], f["low"][i]
    if uptrend and vr >= 3 and c > o and h > l and (c - l) / (h - l) >= 0.75 and rsi < 80:
        out["volume_surge"] = min(1.0, 0.5 + (vr - 3) * 0.1)

    if uptrend and e20 > e50 and l <= e20 * 1.002 and c > e20 and c > o and 45 <= rsi <= 62:
        out["ema_bounce"] = 0.65
    return out


def market_regime(btc_candles):
    """'risk_on' / 'neutral' / 'risk_off' from BTC 15m structure (EMA50/200)."""
    if not btc_candles or len(btc_candles) < MIN_HISTORY:
        return "neutral"
    f = features(btc_candles)
    i = len(btc_candles) - 1
    c, e50, e200 = f["close"][i], f["ema50"][i], f["ema200"][i]
    if e50 is None or e200 is None:
        return "neutral"
    if e50 < e200 and c < e50:
        return "risk_off"
    if e50 > e200 and c > e50:
        return "risk_on"
    return "neutral"


def evaluate(candles, weights, params, regime="neutral", f=None, i=None, threshold_boost=0.0,
             btc_roc36=None):
    """Ensemble decision for bar i (default: last closed candle).

    btc_roc36: BTC's 9h return; when given, a coin must not lag BTC (relative strength)."""
    if len(candles) < MIN_HISTORY:
        return {"signal": "WAIT", "score": 0.0, "reason": "insufficient_history",
                "strategies": {}, "threshold": params["threshold"]}
    f = f or features(candles)
    i = len(candles) - 1 if i is None else i
    price, vol = f["close"][i], f["atr"][i]
    conv = strategy_convictions(f, i)
    contributions = {s: round(conv[s] * weights.get(s, 1.0), 4) for s in STRATEGIES
                     if conv[s] > 0 and weights.get(s, 1.0) > 0}
    score = round(sum(contributions.values()), 4)
    threshold = params["threshold"] + threshold_boost
    base = {"price": price, "atr": vol, "rsi": f["rsi"][i], "volume_ratio": f["vol_ratio"][i],
            "ema20": f["ema20"][i], "ema50": f["ema50"][i], "trend_200": f["ema200"][i],
            "score": score, "threshold": round(threshold, 3), "strategies": contributions,
            "close_time": candles[i][6]}
    atr_pct = vol / price if price and vol else 0
    if atr_pct > 0.035 or atr_pct < 0.0015:
        return {**base, "signal": "WAIT", "reason": "volatility_filter"}
    if f["ema50"][i] is not None and f["ema200"][i] is not None and f["ema50"][i] < f["ema200"][i]:
        return {**base, "signal": "WAIT", "reason": "bear_market_filter"}
    target_pct = vol * params["stop_atr"] * params["tp_r"] / price
    if regime == "risk_off":
        # BTC in a downtrend: only clearly stronger setups (owner 2026-12-05: "hiçbir şey alıp satmıyor";
        # standing aside entirely kept the live bot idle for days).
        threshold += RISK_OFF_EXTRA
        base["threshold"] = round(threshold, 3)
    roc36 = f["roc36"][i]
    if contributions and btc_roc36 is not None and roc36 is not None and roc36 < btc_roc36:
        return {**base, "signal": "WAIT", "reason": "weak_vs_btc"}
    if contributions and target_pct < MIN_TARGET_PCT:
        return {**base, "signal": "WAIT", "reason": "fee_filter"}
    if not contributions:
        return {**base, "signal": "WAIT", "reason": "no_setup"}
    reason = "+".join(sorted(contributions, key=contributions.get, reverse=True))
    if confirmed(len(contributions), score, threshold):
        return {**base, "signal": "BUY", "reason": reason}
    if score >= threshold:
        return {**base, "signal": "WAIT", "reason": "solo:" + reason}
    return {**base, "signal": "WAIT", "reason": "weak:" + reason}


# ---------------------------------------------------------------- learner
def shrunk_expectancy(n, sum_r, bt_n=0, bt_sum_r=0.0):
    """Expectancy (R per trade) shrunk toward 0.

    Live paper trades count fully, backtest trades count half; PRIOR_TRADES pseudo-trades
    at 0R keep a strategy neutral until it has evidence either way.
    """
    return (sum_r + 0.5 * bt_sum_r) / (n + 0.5 * bt_n + PRIOR_TRADES)


def strategy_weight(n, sum_r, bt_n=0, bt_sum_r=0.0):
    """Shrunk expectancy mapped to a bounded weight."""
    return max(WEIGHT_MIN, min(WEIGHT_MAX, math.exp(1.2 * shrunk_expectancy(n, sum_r, bt_n, bt_sum_r))))


def next_risk_multiplier(current, won):
    return min(1.0, current + 0.1) if won else max(0.3, current * 0.9)


# ---------------------------------------------------------------- exits
def step_exit(pos, bar, atr_now, stop_atr):
    """Advance one closed candle for an open long position.

    pos: dict with entry, stop, target, initial_stop, highest. Returns (exit_price, reason) or
    (None, None) and updates stop/highest in place. Stop is checked before target when both
    are touched in the same candle (pessimistic).
    """
    o, h, l = bar[1], bar[2], bar[3]
    if l <= pos["stop"]:
        price = min(pos["stop"], o)
        if pos["stop"] > pos["initial_stop"] + 1e-12:
            reason = "trail_stop" if pos["stop"] > pos["entry"] * (1 + 2 * FEE_RATE) + 1e-12 else "breakeven"
        else:
            reason = "stop_loss"
        return price, reason
    if h >= pos["target"]:
        return max(pos["target"], o), "take_profit"
    pos["highest"] = max(pos["highest"], h)
    risk = pos["entry"] - pos["initial_stop"]
    if risk > 0:
        if pos["highest"] >= pos["entry"] + risk:
            pos["stop"] = max(pos["stop"], pos["entry"] * (1 + 2 * FEE_RATE))
        if pos["highest"] >= pos["entry"] + 1.5 * risk and atr_now:
            pos["stop"] = max(pos["stop"], pos["highest"] - stop_atr * atr_now)
    return None, None


def trade_r(entry, exit_price, initial_stop):
    """Net R multiple after fees and slippage for one unit."""
    risk = entry - initial_stop
    if risk <= 0:
        return 0.0
    filled_exit = exit_price * (1 - SLIPPAGE)
    net = filled_exit * (1 - FEE_RATE) - entry * (1 + FEE_RATE)
    return net / risk


# ---------------------------------------------------------------- optimizer
def _simulate(f, conv_rows, n_bars, start, end, weights, params, only=None):
    """Walk bars [start, end) with one position at a time. Returns list of R multiples."""
    results = []
    pos = None
    held = 0
    for i in range(max(start, MIN_HISTORY), end):
        bar = (0, f["open"][i], f["high"][i], f["low"][i], f["close"][i])
        if pos is not None:
            held += 1
            price, _ = step_exit(pos, bar, f["atr"][i], params["stop_atr"])
            if price is None and held >= MAX_HOLD_BARS:
                risk = pos["entry"] - pos["initial_stop"]
                if f["close"][i] < pos["entry"] + 0.3 * risk:
                    price = f["close"][i]
            if price is not None:
                results.append(trade_r(pos["entry"], price, pos["initial_stop"]))
                pos = None
            continue
        conv = conv_rows[i]
        if conv is None:
            continue
        if only:
            score = conv.get(only, 0.0)
            fire = score > 0
        else:
            votes = [conv[s] * weights.get(s, 1.0) for s in STRATEGIES if conv[s] > 0 and weights.get(s, 1.0) > 0]
            score = sum(votes)
            fire = confirmed(len(votes), score, params["threshold"])
        if not fire or i + 1 >= n_bars:
            continue
        vol, close = f["atr"][i], f["close"][i]
        atr_pct = vol / close if close else 0
        if atr_pct > 0.035 or atr_pct < 0.0015:
            continue
        stop_distance = max(vol * params["stop_atr"], close * 0.006)
        if stop_distance * params["tp_r"] / close < MIN_TARGET_PCT:
            continue
        entry = close * (1 + SLIPPAGE)
        pos = {"entry": entry, "stop": entry - stop_distance, "initial_stop": entry - stop_distance,
               "target": entry + stop_distance * params["tp_r"], "highest": entry}
        held = 0
    return results


def _summary(rs):
    n = len(rs)
    if not n:
        return {"trades": 0, "expectancy_r": 0.0, "win_rate": 0.0, "profit_factor": 0.0, "score": -1.0}
    wins = [r for r in rs if r > 0]
    losses = [-r for r in rs if r <= 0]
    exp_r = sum(rs) / n
    pf = (sum(wins) / sum(losses)) if losses and sum(losses) > 0 else (9.99 if wins else 0.0)
    return {"trades": n, "expectancy_r": round(exp_r, 4), "win_rate": round(len(wins) / n, 4),
            "profit_factor": round(min(pf, 9.99), 3),
            "score": round(exp_r * math.sqrt(n) if n >= 8 else -1.0, 4)}


def optimize(datasets, weights, current, train_fraction=0.65):
    """Walk-forward grid search over PARAM_GRID on several symbols' candles.

    The best combination on the training slice is adopted only if it is also profitable on
    the unseen test slice and beats the current parameters there. Adopted values are blended
    halfway toward the winner so the engine evolves gradually instead of jumping.
    """
    prepared = []
    for candles in datasets:
        if len(candles) < MIN_HISTORY + 100:
            continue
        f = features(candles)
        conv_rows = [strategy_convictions(f, i) if _ready(f, i) else None for i in range(len(candles))]
        split = int(len(candles) * train_fraction)
        prepared.append((f, conv_rows, len(candles), split))
    if not prepared:
        return {"adopted": False, "note": "yetersiz veri", "params": current}

    def run(params, test, only=None):
        rs = []
        for f, conv_rows, n, split in prepared:
            start, end = (split, n) if test else (0, split)
            rs.extend(_simulate(f, conv_rows, n, start, end, weights, params, only))
        return rs

    best, best_train = None, None
    for t in PARAM_GRID["threshold"]:
        for s in PARAM_GRID["stop_atr"]:
            for r in PARAM_GRID["tp_r"]:
                params = {"threshold": t, "stop_atr": s, "tp_r": r}
                summary = _summary(run(params, test=False))
                if best_train is None or summary["score"] > best_train["score"]:
                    best, best_train = params, summary
    best_test = _summary(run(best, test=True))
    current_test = _summary(run(current, test=True))
    adopted = (best_train["score"] > 0 and best_test["trades"] >= 5
               and best_test["expectancy_r"] > 0
               and best_test["expectancy_r"] >= current_test["expectancy_r"])
    new_params = dict(current)
    if adopted:
        for key in new_params:
            new_params[key] = round(current[key] + 0.5 * (best[key] - current[key]), 3)
    per_strategy = {}
    for name in STRATEGIES:
        rs = run(new_params, test=False, only=name) + run(new_params, test=True, only=name)
        per_strategy[name] = {"trades": len(rs), "sum_r": round(sum(rs), 4)}
    if adopted:
        note = "Yeni parametreler test diliminde de kârlı; kademeli olarak benimsendi"
    elif best_train["score"] <= 0:
        note = "Eğitim diliminde kârlı kombinasyon bulunamadı; mevcut ayarlar korundu"
    else:
        note = "En iyi kombinasyon test diliminde doğrulanamadı; mevcut ayarlar korundu"
    return {"adopted": adopted, "params": new_params, "candidate": best,
            "train": best_train, "test": best_test, "current_test": current_test,
            "per_strategy": per_strategy, "note": note, "symbols": len(prepared)}

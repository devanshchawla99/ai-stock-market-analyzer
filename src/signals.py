"""Explainable Buy / Sell / Hold engine.

Contains three things, because the file tree keeps them together:
  1. Technical indicator formulas (SMA, EMA, RSI, MACD)
  2. The rule engine: each rule casts a vote (+1 bullish, -1 bearish, 0 neutral)
     with a weight; the weighted score decides the recommendation and every vote
     carries a reason. Rules 1-6 use prices; rule 7 uses recent news sentiment.
  3. A backtest of the price rules on past data (news is not included, because
     there is no free source of past headlines).
"""

MIN_DAYS = 55  # 50 days for SMA 50 + a 5-day crossover look-back
CROSS_LOOKBACK = 5
VOLUME_SPIKE = 1.5

FORWARD_DAYS = 5
MIN_TEST_DAYS = 20

BASE_MAX_SCORE = 8   # rules 1-6
NEWS_WEIGHT = 2
NEWS_BALANCE = 0.25  # (positive - negative) / total needed for a news vote


class InsufficientData(Exception):
    code = "INSUFFICIENT_DATA"


# ---------- Indicators ----------
# Every function returns a list the same length as the input, with None where
# there is not enough data yet.

def sma(values, period):
    out = [None] * len(values)
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        if i >= period - 1:
            out[i] = total / period
    return out


def ema(values, period):
    """EMA seeded with the SMA of the first `period` values (standard method).

    Leading Nones in the input are skipped, which MACD's signal line needs.
    """
    out = [None] * len(values)
    start = next((i for i, v in enumerate(values) if v is not None), -1)
    if start == -1 or len(values) - start < period:
        return out

    k = 2 / (period + 1)
    prev = sum(values[start:start + period]) / period
    out[start + period - 1] = prev

    for i in range(start + period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi(values, period=14):
    """RSI with Wilder's smoothing."""
    out = [None] * len(values)
    if len(values) <= period:
        return out

    def to_rsi(gain, loss):
        return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)

    gain = loss = 0.0
    for i in range(1, period + 1):
        change = values[i] - values[i - 1]
        if change > 0:
            gain += change
        else:
            loss -= change
    avg_gain = gain / period
    avg_loss = loss / period
    out[period] = to_rsi(avg_gain, avg_loss)

    for i in range(period + 1, len(values)):
        change = values[i] - values[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(change, 0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0)) / period
        out[i] = to_rsi(avg_gain, avg_loss)
    return out


def macd(values, fast=12, slow=26, signal_period=9):
    fast_ema = ema(values, fast)
    slow_ema = ema(values, slow)
    line = [
        None if fast_ema[i] is None or slow_ema[i] is None else fast_ema[i] - slow_ema[i]
        for i in range(len(values))
    ]
    signal = ema(line, signal_period)
    histogram = [
        None if line[i] is None or signal[i] is None else line[i] - signal[i]
        for i in range(len(line))
    ]
    return {"line": line, "signal": signal, "histogram": histogram}


# ---------- Rule engine ----------

def compute_indicators(rows):
    closes = [r["close"] for r in rows]
    return {
        "sma20": sma(closes, 20),
        "sma50": sma(closes, 50),
        "ema20": ema(closes, 20),
        "rsi14": rsi(closes, 14),
        "macd": macd(closes),
    }


def fmt(n):
    return f"{float(n):.2f}"


def evaluate_at(rows, ind, i):
    """Rules 1-6 (price rules) for day i. Used by both the analysis and the backtest."""
    signals = []
    close = rows[i]["close"]
    s20 = ind["sma20"][i]
    s50 = ind["sma50"][i]

    # 1. Trend: 20-day SMA vs 50-day SMA (weight 2)
    if s20 is not None and s50 is not None:
        up = s20 > s50
        signals.append({
            "id": "trend",
            "weight": 2,
            "vote": 1 if up else -1,
            "text": (f"Uptrend: 20-day SMA ({fmt(s20)}) is above 50-day SMA ({fmt(s50)})" if up
                     else f"Downtrend: 20-day SMA ({fmt(s20)}) is below 50-day SMA ({fmt(s50)})"),
        })

    # 2. Crossover in the last few days: golden cross / death cross (weight 1)
    cross = 0
    for j in range(max(1, i - CROSS_LOOKBACK + 1), i + 1):
        a0, b0 = ind["sma20"][j - 1], ind["sma50"][j - 1]
        a1, b1 = ind["sma20"][j], ind["sma50"][j]
        if any(v is None for v in (a0, b0, a1, b1)):
            continue
        if a0 <= b0 and a1 > b1:
            cross = 1
        if a0 >= b0 and a1 < b1:
            cross = -1
    signals.append({
        "id": "crossover",
        "weight": 1,
        "vote": cross,
        "text": (f"Golden cross: 20-day SMA crossed above 50-day SMA in the last {CROSS_LOOKBACK} days" if cross == 1
                 else f"Death cross: 20-day SMA crossed below 50-day SMA in the last {CROSS_LOOKBACK} days" if cross == -1
                 else f"No SMA crossover in the last {CROSS_LOOKBACK} days"),
    })

    # 3. Price vs 20-day EMA (weight 1)
    e20 = ind["ema20"][i]
    if e20 is not None:
        above = close > e20
        signals.append({
            "id": "ema",
            "weight": 1,
            "vote": 1 if above else -1,
            "text": (f"Price ({fmt(close)}) is above its 20-day EMA ({fmt(e20)})" if above
                     else f"Price ({fmt(close)}) is below its 20-day EMA ({fmt(e20)})"),
        })

    # 4. MACD histogram: momentum (weight 1)
    hist = ind["macd"]["histogram"][i]
    if hist is not None:
        positive = hist > 0
        signals.append({
            "id": "macd",
            "weight": 1,
            "vote": 1 if positive else -1,
            "text": (f"MACD histogram is positive ({fmt(hist)}): momentum is strengthening" if positive
                     else f"MACD histogram is negative ({fmt(hist)}): momentum is weakening"),
        })

    # 5. RSI: overbought / oversold (weight 2)
    r = ind["rsi14"][i]
    if r is not None:
        vote = 0
        text = f"RSI is {fmt(r)}: neither overbought nor oversold"
        if r < 30:
            vote, text = 1, f"RSI is {fmt(r)}: oversold, a rebound is possible"
        if r > 70:
            vote, text = -1, f"RSI is {fmt(r)}: overbought, a pullback is possible"
        signals.append({"id": "rsi", "weight": 2, "vote": vote, "text": text})

    # 6. Volume spike confirms the day's direction (weight 1)
    if i >= 20 and rows[i].get("volume"):
        volumes = [rows[j]["volume"] for j in range(i - 20, i) if rows[j].get("volume")]
        avg = sum(volumes) / len(volumes) if volumes else 0
        if avg > 0:
            ratio = rows[i]["volume"] / avg
            up_day = close >= rows[i - 1]["close"]
            spike = ratio > VOLUME_SPIKE
            signals.append({
                "id": "volume",
                "weight": 1,
                "vote": (1 if up_day else -1) if spike else 0,
                "text": (f"Volume is {fmt(ratio)}x its 20-day average on a {'rising' if up_day else 'falling'} day"
                         if spike else f"Volume is normal ({fmt(ratio)}x its 20-day average)"),
            })

    score = sum(s["vote"] * s["weight"] for s in signals)
    return score, signals


def news_signal(news):
    """Rule 7: recent news sentiment (weight 2). Not used by the backtest."""
    news = news or {}
    status = news.get("status")
    if status != "ok" or not news.get("total"):
        text = ("Too few recent headlines to judge news sentiment" if status == "too_few"
                else "News sentiment is unavailable right now")
        return {"id": "news", "weight": NEWS_WEIGHT, "vote": 0, "text": text}

    pos = news.get("positive", 0)
    neg = news.get("negative", 0)
    neu = news.get("neutral", 0)
    balance = (pos - neg) / news["total"]

    if balance >= NEWS_BALANCE and pos >= 2:
        vote, mood = 1, "mostly positive"
    elif balance <= -NEWS_BALANCE and neg >= 2:
        vote, mood = -1, "mostly negative"
    else:
        vote, mood = 0, "mixed or neutral"

    return {
        "id": "news",
        "weight": NEWS_WEIGHT,
        "vote": vote,
        "text": (f"News in the last {news.get('days', 7)} days is {mood}: "
                 f"{pos} positive, {neg} negative, {neu} neutral headlines"),
    }


def to_recommendation(score):
    if score >= 4:
        return "STRONG BUY"
    if score >= 2:
        return "BUY"
    if score == 1:
        return "WEAK BUY"
    if score == 0:
        return "HOLD"
    if score == -1:
        return "WEAK SELL"
    if score >= -3:
        return "SELL"
    return "STRONG SELL"


def direction(recommendation):
    if "BUY" in recommendation:
        return 1
    if "SELL" in recommendation:
        return -1
    return 0


def agreement(signals, dirn):
    bullish = sum(1 for s in signals if s["vote"] > 0)
    bearish = sum(1 for s in signals if s["vote"] < 0)
    neutral = sum(1 for s in signals if s["vote"] == 0)
    active = bullish + bearish
    agreeing = bullish if dirn > 0 else bearish if dirn < 0 else 0
    return {
        "bullish": bullish,
        "bearish": bearish,
        "neutral": neutral,
        "agreeing": agreeing,
        "active": active,
        "confidence": round(agreeing / active * 100) if dirn != 0 and active > 0 else None,
    }


def analyze(rows, news=None):
    """`news` is the summary from news.py, or None to leave the news rule out."""
    if not isinstance(rows, list) or len(rows) < MIN_DAYS:
        count = len(rows) if isinstance(rows, list) else 0
        raise InsufficientData(f"At least {MIN_DAYS} trading days are needed; got {count}")

    ind = compute_indicators(rows)
    i = len(rows) - 1
    score, signals = evaluate_at(rows, ind, i)

    max_score = BASE_MAX_SCORE
    if news is not None:
        signal = news_signal(news)
        signals.append(signal)
        score += signal["vote"] * signal["weight"]
        max_score += NEWS_WEIGHT

    recommendation = to_recommendation(score)
    dirn = direction(recommendation)

    return {
        "recommendation": recommendation,
        "score": score,
        "maxScore": max_score,
        "agreement": agreement(signals, dirn),
        "signals": signals,
        "latest": {
            "date": rows[i]["date"],
            "close": rows[i]["close"],
            "sma20": ind["sma20"][i],
            "sma50": ind["sma50"][i],
            "ema20": ind["ema20"][i],
            "rsi14": ind["rsi14"][i],
            "macd": ind["macd"]["line"][i],
            "macdSignal": ind["macd"]["signal"][i],
            "macdHistogram": ind["macd"]["histogram"][i],
        },
        "indicators": ind,
    }


# ---------- Backtest ----------
# Rule: after each day's close, hold the stock if the signal is a BUY, stay out
# if it is a SELL, and keep the previous position on HOLD. The signal from day i
# is applied to the return from day i to day i+1, so the test never uses future
# data. Only the price rules (1-6) are used. Trading costs are not included.

def backtest(rows):
    start = MIN_DAYS - 1
    end = len(rows) - 1
    test_days = end - start

    if test_days < MIN_TEST_DAYS:
        return {"insufficient": True, "testDays": max(0, test_days), "minTestDays": MIN_TEST_DAYS}

    ind = compute_indicators(rows)
    position = 0
    strategy_growth = 1.0
    trades = 0
    days_in_market = 0
    buy_signals = 0
    buy_hits = 0

    for i in range(start, end):
        score, _ = evaluate_at(rows, ind, i)
        dirn = direction(to_recommendation(score))

        new_position = 1 if dirn > 0 else 0 if dirn < 0 else position
        if new_position != position:
            trades += 1
        position = new_position

        day_return = rows[i + 1]["close"] / rows[i]["close"] - 1
        if position == 1:
            strategy_growth *= 1 + day_return
            days_in_market += 1

        if dirn > 0 and i + FORWARD_DAYS <= end:
            buy_signals += 1
            if rows[i + FORWARD_DAYS]["close"] > rows[i]["close"]:
                buy_hits += 1

    return {
        "insufficient": False,
        "startDate": rows[start]["date"],
        "endDate": rows[end]["date"],
        "testDays": test_days,
        "strategyReturn": strategy_growth - 1,
        "buyAndHoldReturn": rows[end]["close"] / rows[start]["close"] - 1,
        "trades": trades,
        "timeInMarket": days_in_market / test_days,
        "buySignals": buy_signals,
        "buyHitRate": buy_hits / buy_signals if buy_signals else None,
        "forwardDays": FORWARD_DAYS,
    }
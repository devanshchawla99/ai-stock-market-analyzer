"""Risk metrics from daily closing prices.

Sharpe ratio uses a 0% risk-free rate unless RISK_FREE_RATE is set (e.g. 0.065).
"""

import math
import os

TRADING_DAYS = 252


def risk_metrics(rows, risk_free_rate=None):
    if risk_free_rate is None:
        try:
            risk_free_rate = float(os.getenv("RISK_FREE_RATE") or 0)
        except ValueError:
            risk_free_rate = 0.0

    closes = [r["close"] for r in rows]
    if len(closes) < 2:
        return None

    returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]

    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / max(1, len(returns) - 1)
    daily_vol = math.sqrt(variance)

    annualized_volatility = daily_vol * math.sqrt(TRADING_DAYS)
    annualized_return = mean * TRADING_DAYS
    sharpe_ratio = ((annualized_return - risk_free_rate) / annualized_volatility
                    if annualized_volatility > 0 else None)

    peak = closes[0]
    max_drawdown = 0.0
    for c in closes:
        peak = max(peak, c)
        max_drawdown = min(max_drawdown, c / peak - 1)

    return {
        "days": len(closes),
        "periodReturn": closes[-1] / closes[0] - 1,
        "annualizedVolatility": annualized_volatility,
        "annualizedReturn": annualized_return,
        "sharpeRatio": sharpe_ratio,
        "riskFreeRate": risk_free_rate,
        "maxDrawdown": max_drawdown,
        "periodHigh": max(closes),
        "periodLow": min(closes),
    }
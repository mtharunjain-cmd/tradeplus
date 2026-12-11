import math
import datetime
import numpy as np

def parse_iso_date(ts_str):
    if not ts_str:
        return datetime.datetime.now(datetime.timezone.utc).date()
    clean = ts_str.strip().rstrip("Z")[:19]
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(clean, fmt).date()
        except Exception:
            continue
    return datetime.datetime.now(datetime.timezone.utc).date()

def calculate_xirr(cash_flows):
    """
    Calculate XIRR from a list of (date, amount) tuples.
    Convention: deposits/outflows are negative, withdrawals/ending value are positive.
    Returns annualized rate as percentage (e.g., 14.25) or None if cannot converge / insufficient span.
    """
    if not cash_flows or len(cash_flows) < 2:
        return None
    has_pos = any(amt > 0 for _, amt in cash_flows)
    has_neg = any(amt < 0 for _, amt in cash_flows)
    if not (has_pos and has_neg):
        return None

    sorted_cf = sorted(cash_flows, key=lambda x: x[0])
    d0 = sorted_cf[0][0]
    total_days = (sorted_cf[-1][0] - d0).days
    if total_days < 1:
        return None

    def xnpv(rate):
        if rate <= -0.9999:
            return float("inf")
        return sum(amt / ((1.0 + rate) ** ((d - d0).days / 365.0)) for d, amt in sorted_cf)

    def dxnpv(rate):
        return sum(
            -((d - d0).days / 365.0) * amt / ((1.0 + rate) ** (((d - d0).days / 365.0) + 1.0))
            for d, amt in sorted_cf
        )

    # Newton-Raphson with fallback bisection
    rate = 0.1
    for _ in range(100):
        f = xnpv(rate)
        df = dxnpv(rate)
        if abs(f) < 1e-6:
            return round(rate * 100.0, 2)
        if df == 0 or not math.isfinite(df):
            break
        new_rate = rate - f / df
        if new_rate <= -0.999 or new_rate > 100.0 or not math.isfinite(new_rate):
            break
        if abs(new_rate - rate) < 1e-7:
            return round(new_rate * 100.0, 2)
        rate = new_rate

    # Bisection fallback between -0.99 and 10.0
    low, high = -0.99, 10.0
    f_low, f_high = xnpv(low), xnpv(high)
    if f_low * f_high > 0:
        return None
    for _ in range(100):
        mid = (low + high) / 2.0
        f_mid = xnpv(mid)
        if abs(f_mid) < 1e-6 or (high - low) / 2.0 < 1e-7:
            return round(mid * 100.0, 2)
        if f_low * f_mid <= 0:
            high, f_high = mid, f_mid
        else:
            low, f_low = mid, f_mid
    return None

def calculate_cagr(start_value, end_value, days):
    """Calculate Compound Annual Growth Rate (%) given start value, end value, and elapsed days."""
    if start_value <= 0 or end_value <= 0 or days < 1:
        return None
    years = days / 365.0
    try:
        cagr = ((end_value / start_value) ** (1.0 / years) - 1.0) * 100.0
        if not math.isfinite(cagr) or abs(cagr) > 10000:
            return None
        return round(cagr, 2)
    except Exception:
        return None

def calculate_twr(sub_period_returns):
    """
    Calculate Time-Weighted Return (%) from a list of sub-period decimal returns (e.g., [0.05, -0.02, 0.03]).
    """
    if not sub_period_returns:
        return 0.0
    compounded = 1.0
    for r in sub_period_returns:
        compounded *= (1.0 + float(r))
    return round((compounded - 1.0) * 100.0, 2)

def calculate_drawdown(equity_curve):
    """
    Calculate maximum drawdown (%) from a list of portfolio values.
    Returns (max_drawdown_pct, current_drawdown_pct).
    """
    if not equity_curve or len(equity_curve) < 2:
        return 0.0, 0.0
    peak = float(equity_curve[0])
    max_dd = 0.0
    curr_dd = 0.0
    for val in equity_curve:
        v = float(val)
        if v > peak:
            peak = v
        if peak > 0:
            dd = ((v - peak) / peak) * 100.0
            if dd < max_dd:
                max_dd = dd
            curr_dd = dd
    return round(max_dd, 2), round(curr_dd, 2)

def calculate_risk_metrics(portfolio_returns, benchmark_returns=None, risk_free_rate_annual=0.065):
    """
    Calculate annualized volatility (%), Sharpe ratio, and Beta from daily decimal return series.
    Requires at least 5 observations; returns None with explanatory note when data is insufficient.
    """
    if not portfolio_returns or len(portfolio_returns) < 5:
        return {
            "volatility_pct": None,
            "sharpe_ratio": None,
            "beta": None,
            "note": "Insufficient return history (minimum 5 trading days required)."
        }

    arr = np.array(portfolio_returns, dtype=float)
    std_daily = float(np.std(arr, ddof=1))
    vol_annual = std_daily * math.sqrt(252) * 100.0

    rf_daily = risk_free_rate_annual / 252.0
    mean_excess = float(np.mean(arr - rf_daily))
    sharpe = (mean_excess / std_daily) * math.sqrt(252) if std_daily > 1e-9 else None

    beta = None
    if benchmark_returns and len(benchmark_returns) == len(portfolio_returns) and len(benchmark_returns) >= 5:
        b_arr = np.array(benchmark_returns, dtype=float)
        b_var = float(np.var(b_arr, ddof=1))
        if b_var > 1e-12:
            cov = float(np.cov(arr, b_arr, ddof=1)[0][1])
            beta = round(cov / b_var, 2)

    return {
        "volatility_pct": round(vol_annual, 2),
        "sharpe_ratio": round(sharpe, 2) if sharpe is not None else None,
        "beta": beta,
        "note": "Computed using daily returns (252 trading days/yr, 6.5% India 10Y risk-free benchmark)."
    }

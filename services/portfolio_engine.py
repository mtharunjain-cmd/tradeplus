import datetime
from database.connection import get_connection, db_transaction, utc_now_iso
from services.market_data import get_quote, get_mf_nav
from services.performance import (
    parse_iso_date,
    calculate_xirr,
    calculate_cagr,
    calculate_twr,
    calculate_drawdown,
    calculate_risk_metrics,
)

# Reference sector mapping for popular NSE/BSE equities (unknowns stay "Unclassified")
SECTOR_MAP = {
    "RELIANCE.NS": "Energy & Conglomerate",
    "TCS.NS": "IT Services",
    "INFY.NS": "IT Services",
    "WIPRO.NS": "IT Services",
    "HCLTECH.NS": "IT Services",
    "HDFCBANK.NS": "Banking & Finance",
    "ICICIBANK.NS": "Banking & Finance",
    "SBIN.NS": "Banking & Finance",
    "KOTAKBANK.NS": "Banking & Finance",
    "AXISBANK.NS": "Banking & Finance",
    "BAJFINANCE.NS": "Banking & Finance",
    "ITC.NS": "FMCG",
    "HINDUNILVR.NS": "FMCG",
    "TATAMOTORS.NS": "Automobile",
    "MARUTI.NS": "Automobile",
    "M&M.NS": "Automobile",
    "ZOMATO.NS": "Consumer Tech",
    "SUNPHARMA.NS": "Pharma & Healthcare",
    "LT.NS": "Infrastructure",
    "BHARTIARTL.NS": "Telecom",
}

BENCHMARKS = {
    "^NSEI": {"symbol": "^NSEI", "name": "NIFTY 50 (India)", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^CRSLDX": {"symbol": "^CRSLDX", "name": "NIFTY 500 (India)", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^NSEBANK": {"symbol": "^NSEBANK", "name": "NIFTY Bank (India)", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^CNXIT": {"symbol": "^CNXIT", "name": "NIFTY IT (India)", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^NSMIDCP": {"symbol": "^NSMIDCP", "name": "NIFTY Next 50 / Midcap", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^BSESN": {"symbol": "^BSESN", "name": "BSE SENSEX (India)", "index_type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
    "^INDIAVIX": {"symbol": "^INDIAVIX", "name": "India VIX (Volatility)", "index_type": "Volatility Index", "source": "yfinance (delayed/indicative)"},
    "^GSPC": {"symbol": "^GSPC", "name": "S&P 500 (US Global)", "index_type": "Price Index (USD)", "source": "yfinance (delayed/indicative)"},
    "^NDX": {"symbol": "^NDX", "name": "NASDAQ 100 (US Tech)", "index_type": "Price Index (USD)", "source": "yfinance (delayed/indicative)"},
    "^DJI": {"symbol": "^DJI", "name": "Dow Jones (US Global)", "index_type": "Price Index (USD)", "source": "yfinance (delayed/indicative)"},
    "^FTSE": {"symbol": "^FTSE", "name": "FTSE 100 (UK Global)", "index_type": "Price Index (GBP)", "source": "yfinance (delayed/indicative)"},
    "^N225": {"symbol": "^N225", "name": "Nikkei 225 (Japan)", "index_type": "Price Index (JPY)", "source": "yfinance (delayed/indicative)"},
}

def is_etf_symbol(symbol):
    s = symbol.upper()
    return any(tag in s for tag in ("BEES", "ETF", "GOLD", "SILVER", "NIFTY", "SENSEX", "JUNIOR", "LIQUID"))

def get_sector(symbol):
    if is_etf_symbol(symbol):
        return "ETF / Index"
    return SECTOR_MAP.get(symbol.upper(), "Unclassified")

def record_dividend(symbol, ex_date, amount_per_share, qty, user_id=1, db_path=None):
    amt = float(amount_per_share)
    q = float(qty)
    if amt <= 0 or q <= 0:
        return False, "Dividend amount and quantity must be positive."
    total = round(amt * q, 2)
    ts = utc_now_iso()
    with db_transaction(db_path) as conn:
        acc = conn.execute("SELECT cash FROM account WHERE user_id=?", (user_id,)).fetchone()
        new_cash = round(float(acc["cash"]) + total, 2)
        conn.execute("UPDATE account SET cash=? WHERE user_id=?", (new_cash, user_id))
        conn.execute(
            """INSERT INTO dividends (user_id, symbol, ex_date, amount_per_share, qty, total_amount, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, symbol.strip().upper(), ex_date, amt, q, total, ts),
        )
        conn.execute(
            """INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note)
               VALUES (?, ?, 'DIVIDEND', ?, ?, ?)""",
            (user_id, ts, total, new_cash, f"Dividend: {symbol.upper()} ({q} x ₹{amt})"),
        )
    return True, f"Recorded ₹{total:,.2f} dividend for {symbol.upper()}."

def get_dashboard_summary(benchmark_symbol="^NSEI", date_range="ALL", user_id=1, db_path=None):
    conn = get_connection(db_path)
    try:
        acc = dict(conn.execute("SELECT * FROM account WHERE user_id=?", (user_id,)).fetchone())
        holdings_rows = conn.execute("SELECT * FROM holdings WHERE user_id=?", (user_id,)).fetchall()
        positions_rows = conn.execute("SELECT * FROM positions WHERE user_id=?", (user_id,)).fetchall()
        mf_rows = conn.execute("SELECT * FROM mf_holdings WHERE user_id=?", (user_id,)).fetchall()
        cash_txs = [dict(r) for r in conn.execute("SELECT * FROM cash_transactions WHERE user_id=? ORDER BY timestamp ASC, id ASC", (user_id,)).fetchall()]
        recent_orders = [dict(r) for r in conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10", (user_id,)).fetchall()]
        div_total = conn.execute("SELECT COALESCE(SUM(total_amount), 0) FROM dividends WHERE user_id=?", (user_id,)).fetchone()[0]
        total_charges = conn.execute("SELECT COALESCE(SUM(charges), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (user_id,)).fetchone()[0]
        total_realized_pnl = conn.execute("SELECT COALESCE(SUM(realized_pnl), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (user_id,)).fetchone()[0]
    finally:
        conn.close()

    stocks_val, stocks_inv = 0.0, 0.0
    etfs_val, etfs_inv = 0.0, 0.0
    mis_val, mis_unrealized = 0.0, 0.0
    mf_val, mf_inv = 0.0, 0.0
    todays_pnl = 0.0
    stale_symbols = []
    sector_totals = {}
    concentration_list = []

    for h in holdings_rows:
        q = get_quote(h["symbol"], db_path=db_path)
        ltp = q["price"] if q else h["avg_price"]
        prev_close = q.get("prev_close", ltp) if q else ltp
        if not q or q.get("is_stale"):
            stale_symbols.append(h["symbol"])

        inv = h["qty"] * h["avg_price"]
        curr = h["qty"] * ltp
        todays_pnl += (ltp - prev_close) * h["qty"]

        if is_etf_symbol(h["symbol"]):
            etfs_inv += inv
            etfs_val += curr
        else:
            stocks_inv += inv
            stocks_val += curr

        sec = get_sector(h["symbol"])
        sector_totals[sec] = round(sector_totals.get(sec, 0.0) + curr, 2)
        concentration_list.append({"symbol": h["symbol"], "value": round(curr, 2), "sector": sec})

    for p in positions_rows:
        q = get_quote(p["symbol"], db_path=db_path)
        ltp = q["price"] if q else p["avg_price"]
        if not q or q.get("is_stale"):
            stale_symbols.append(p["symbol"])
        locked = abs(p["qty"]) * p["avg_price"]
        pnl = (ltp - p["avg_price"]) * p["qty"]
        mis_val += (locked + pnl)
        mis_unrealized += pnl
        todays_pnl += pnl

    for m in mf_rows:
        nav_d = get_mf_nav(m["scheme_code"], db_path=db_path)
        nav = nav_d["nav"] if nav_d else m["avg_nav"]
        if not nav_d or nav_d.get("is_stale"):
            stale_symbols.append(f"MF:{m['scheme_code']}")
        inv = m["units"] * m["avg_nav"]
        curr = m["units"] * nav
        mf_inv += inv
        mf_val += curr
        sector_totals["Mutual Funds"] = round(sector_totals.get("Mutual Funds", 0.0) + curr, 2)

    cash = float(acc["cash"])
    portfolio_value = round(stocks_val + etfs_val + mis_val + mf_val, 2)
    total_invested = round(stocks_inv + etfs_inv + mf_inv, 2)
    net_worth = round(cash + portfolio_value, 2)
    unrealized_pnl = round((stocks_val - stocks_inv) + (etfs_val - etfs_inv) + (mf_val - mf_inv) + mis_unrealized, 2)

    # External cash-flow accounting (Deposits & Withdrawals only)
    ext_flows = [tx for tx in cash_txs if tx["tx_type"] in ("DEPOSIT", "WITHDRAWAL")]
    net_external_capital = round(sum(float(tx["amount"]) for tx in ext_flows), 2)
    if net_external_capital <= 0:
        net_external_capital = float(acc["initial_capital"])

    overall_pnl = round(net_worth - net_external_capital, 2)
    abs_return_pct = round((overall_pnl / net_external_capital) * 100.0, 2) if net_external_capital else 0.0

    # XIRR from dated external cash flows + ending net worth
    today = datetime.datetime.now(datetime.timezone.utc).date()
    xirr_flows = []
    for tx in ext_flows:
        d = parse_iso_date(tx["timestamp"])
        # Deposit into portfolio = negative outflow for investor; withdrawal = positive inflow
        xirr_flows.append((d, -float(tx["amount"])))
    xirr_flows.append((today, net_worth))
    xirr_pct = calculate_xirr(xirr_flows)

    # CAGR & elapsed days
    start_date = parse_iso_date(ext_flows[0]["timestamp"]) if ext_flows else parse_iso_date(acc.get("created_at"))
    elapsed_days = max(0, (today - start_date).days)
    cagr_pct = calculate_cagr(net_external_capital, net_worth, elapsed_days) if elapsed_days >= 7 else None

    # Time-Weighted Return (TWR) approximation across external cash flow points
    twr_pct = abs_return_pct
    if len(ext_flows) > 1:
        sub_returns = []
        running_val = float(ext_flows[0]["amount"])
        for tx in ext_flows[1:]:
            amt = float(tx["amount"])
            if running_val > 0:
                sub_returns.append(0.0)
            running_val += amt
        if running_val > 0:
            sub_returns.append((net_worth - running_val) / running_val)
        twr_pct = calculate_twr(sub_returns)

    # Asset Allocation
    asset_allocation = [
        {"label": "Virtual Cash", "value": round(cash, 2)},
        {"label": "Equities (CNC)", "value": round(stocks_val, 2)},
        {"label": "ETFs", "value": round(etfs_val, 2)},
        {"label": "Mutual Funds", "value": round(mf_val, 2)},
        {"label": "Intraday (MIS)", "value": round(mis_val, 2)},
    ]

    # Sector Allocation
    sector_allocation = [{"sector": k, "value": v} for k, v in sorted(sector_totals.items(), key=lambda x: x[1], reverse=True)]

    # Stock Concentration (% of total invested portfolio)
    concentration_list.sort(key=lambda x: x["value"], reverse=True)
    for item in concentration_list:
        item["weight_pct"] = round((item["value"] / portfolio_value) * 100.0, 2) if portfolio_value > 0 else 0.0
    top3_weight = round(sum(x["weight_pct"] for x in concentration_list[:3]), 2)

    # Benchmark comparison
    bench_meta = BENCHMARKS.get(benchmark_symbol, BENCHMARKS["^NSEI"]).copy()
    bench_q = get_quote(bench_meta["symbol"], db_path=db_path)
    bench_now = bench_q["price"] if bench_q else None
    bench_start = float(acc.get("nifty_start_price") or 24000.0) if bench_meta["symbol"] == "^NSEI" else bench_now
    bench_ret_pct = round(((bench_now - bench_start) / bench_start) * 100.0, 2) if (bench_now and bench_start) else 0.0
    alpha_pct = round(abs_return_pct - bench_ret_pct, 2)

    # Equity curve & drawdown from cash_transactions balance history
    bal_curve = [float(tx["balance_after"]) for tx in cash_txs] + [net_worth]
    max_dd, curr_dd = calculate_drawdown(bal_curve)
    risk = calculate_risk_metrics([])  # Requires multi-day EOD valuation snapshots

    return {
        "phase": "Phase 2: Portfolio & Dashboard",
        "date_range": date_range,
        "kpis": {
            "net_worth": net_worth,
            "total_invested": total_invested,
            "current_portfolio_value": portfolio_value,
            "available_cash": round(cash, 2),
            "net_external_capital": net_external_capital,
            "todays_pnl": round(todays_pnl, 2),
            "overall_pnl": overall_pnl,
            "absolute_return_pct": abs_return_pct,
            "realized_pnl": round(total_realized_pnl, 2),
            "unrealized_pnl": unrealized_pnl,
            "total_charges": round(total_charges, 2),
            "dividend_income": round(div_total, 2),
            "stocks_value": round(stocks_val, 2),
            "etfs_value": round(etfs_val, 2),
            "mf_value": round(mf_val, 2),
            "xirr_pct": xirr_pct,
            "cagr_pct": cagr_pct,
            "twr_pct": twr_pct,
            "elapsed_days": elapsed_days,
            "max_drawdown_pct": max_dd,
            "current_drawdown_pct": curr_dd,
        },
        "risk_metrics": risk,
        "benchmark": {
            "symbol": bench_meta["symbol"],
            "name": bench_meta["name"],
            "index_type": bench_meta["index_type"],
            "source": bench_meta["source"],
            "current_level": bench_now,
            "return_pct": bench_ret_pct,
            "alpha_pct": alpha_pct,
        },
        "asset_allocation": asset_allocation,
        "sector_allocation": sector_allocation,
        "concentration": {
            "holdings": concentration_list[:10],
            "top3_weight_pct": top3_weight,
            "warning": "High concentration: Top 3 holdings exceed 50% of invested portfolio." if top3_weight > 50 else None,
        },
        "freshness": {
            "status": "STALE_WARNING" if stale_symbols else "FRESH",
            "stale_symbols": stale_symbols,
            "checked_at": utc_now_iso(),
        },
        "recent_orders": recent_orders,
        "recent_cash_txs": list(reversed(cash_txs[-10:])),
    }


def get_asset_purchase_chart(asset_type, identifier, user_id=1, db_path=None):
    """
    Zerodha-style per-stock / per-MF evaluation payload:
    Returns historical price/NAV series + dated purchase dots (date, price, qty, invested_amount).
    """
    conn = get_connection(db_path)
    try:
        if asset_type.upper() == "MF":
            code = str(identifier).strip()
            holding = conn.execute("SELECT * FROM mf_holdings WHERE user_id=? AND scheme_code=?", (user_id, code)).fetchone()
            txs = [dict(r) for r in conn.execute(
                "SELECT timestamp, side, units, nav, amount, charges FROM mutual_fund_transactions WHERE user_id=? AND scheme_code=? ORDER BY timestamp ASC",
                (user_id, code),
            ).fetchall()]
            from services.mutual_fund_data import get_mf_full_history
            hist_data = get_mf_full_history(code, db_path=db_path)
            series = []
            if hist_data and hist_data.get("history"):
                h = hist_data["history"][-250:]
                series = [{"date": p["date"], "price": p["nav"]} for p in h]
            buys = [{
                "date": parse_iso_date(tx["timestamp"]).isoformat(),
                "price": round(float(tx["nav"]), 4),
                "qty": round(float(tx["units"]), 4),
                "amount": round(float(tx["amount"]), 2),
                "side": tx["side"],
            } for tx in txs]
            return {
                "ok": True,
                "asset_type": "MF",
                "identifier": code,
                "name": holding["scheme_name"] if holding else (hist_data["scheme_name"] if hist_data else code),
                "holding": dict(holding) if holding else None,
                "series": series,
                "transactions": buys,
            }
        else:
            sym = str(identifier).strip().upper()
            holding = conn.execute("SELECT * FROM holdings WHERE user_id=? AND symbol=?", (user_id, sym)).fetchone()
            txs = [dict(r) for r in conn.execute(
                "SELECT timestamp, side, product, qty, price, charges FROM stock_transactions WHERE user_id=? AND symbol=? ORDER BY timestamp ASC",
                (user_id, sym),
            ).fetchall()]
            from services.market_data import get_chart_ohlc
            ohlc = get_chart_ohlc(sym, "1Y", db_path=db_path)
            series = []
            if ohlc and ohlc.get("candles"):
                import datetime as _dt
                for c in ohlc["candles"]:
                    d_str = _dt.datetime.fromtimestamp(c["time"] - 19800, _dt.timezone.utc).strftime("%Y-%m-%d")
                    series.append({"date": d_str, "price": c["close"]})
            buys = [{
                "date": parse_iso_date(tx["timestamp"]).isoformat(),
                "price": round(float(tx["price"]), 2),
                "qty": int(tx["qty"]),
                "amount": round(float(tx["qty"]) * float(tx["price"]), 2),
                "side": tx["side"],
            } for tx in txs]
            return {
                "ok": True,
                "asset_type": "STOCK",
                "identifier": sym,
                "name": holding["name"] if holding else sym,
                "holding": dict(holding) if holding else None,
                "series": series,
                "transactions": buys,
            }
    finally:
        conn.close()

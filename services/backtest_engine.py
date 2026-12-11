import json
import math
import datetime
import numpy as np
import pandas as pd
from config import Config
from database.connection import get_connection, db_transaction, utc_now_iso
from services.charges import calculate_charges
from services.performance import calculate_cagr, calculate_drawdown
from services.market_data import _read_cache, _write_cache

try:
    import yfinance as yf
except ImportError:
    yf = None

STRATEGIES = {
    "sma_crossover": {
        "name": "SMA Crossover",
        "description": "Buy when Fast SMA crosses above Slow SMA; sell when Fast SMA crosses below Slow SMA.",
        "default_params": {"fast": 20, "slow": 50},
    },
    "ema_crossover": {
        "name": "EMA Crossover",
        "description": "Buy when Fast EMA crosses above Slow EMA; sell when Fast EMA crosses below Slow EMA.",
        "default_params": {"fast": 12, "slow": 26},
    },
    "rsi_reversion": {
        "name": "RSI Mean Reversion",
        "description": "Buy when RSI(period) drops below oversold threshold; sell when it rises above overbought threshold.",
        "default_params": {"period": 14, "oversold": 30, "overbought": 70},
    },
    "macd_crossover": {
        "name": "MACD Signal Crossover",
        "description": "Buy when MACD line crosses above Signal line; sell when MACD crosses below Signal line.",
        "default_params": {"fast": 12, "slow": 26, "signal": 9},
    },
    "bollinger_band": {
        "name": "Bollinger Band Reversion",
        "description": "Buy when Close drops below Lower Band; sell when Close rises above Upper Band.",
        "default_params": {"period": 20, "std_dev": 2.0},
    },
}

def fetch_backtest_ohlcv(symbol, start_date, end_date, interval="1d", db_path=None):
    """
    Fetch split/dividend-adjusted historical OHLCV from yfinance with SQLite caching.
    Returns (DataFrame, metadata_dict) or (None, error_dict).
    """
    sym = symbol.strip().upper()
    cache_key = f"bt_ohlcv:{sym}:{start_date}:{end_date}:{interval}"
    cached, is_stale = _read_cache(cache_key, 3600 * 6, db_path=db_path)
    if cached and not is_stale and cached.get("rows"):
        df = pd.DataFrame(cached["rows"])
        return df, cached.get("meta", {})

    if yf is None:
        return None, {"error": "yfinance is not installed in this environment."}

    try:
        t = yf.Ticker(sym)
        df = t.history(start=start_date, end=end_date, interval=interval, auto_adjust=True)
        if df is None or df.empty:
            return None, {"error": f"No historical OHLCV data returned for {sym} between {start_date} and {end_date}."}

        df = df.dropna(subset=["Open", "High", "Low", "Close"]).copy()
        rows = []
        for idx, r in df.iterrows():
            rows.append({
                "date": idx.strftime("%Y-%m-%d"),
                "open": round(float(r["Open"]), 4),
                "high": round(float(r["High"]), 4),
                "low": round(float(r["Low"]), 4),
                "close": round(float(r["Close"]), 4),
                "volume": int(r["Volume"]) if not pd.isna(r["Volume"]) else 0,
            })

        meta = {
            "symbol": sym,
            "source": "yfinance (split & dividend adjusted)",
            "interval": interval,
            "bars": len(rows),
            "start_actual": rows[0]["date"] if rows else start_date,
            "end_actual": rows[-1]["date"] if rows else end_date,
        }
        _write_cache(cache_key, "BT_OHLCV", sym, {"rows": rows, "meta": meta}, meta["source"], meta["end_actual"], db_path=db_path)
        return pd.DataFrame(rows), meta
    except Exception as e:
        return None, {"error": str(e)}

def _generate_signals(df, strategy_key, params):
    """
    Generate raw entry (+1) and exit (-1) signals using ONLY data available up to bar i close.
    Execution engine applies these signals on bar i+1 Open to strictly prevent look-ahead bias.
    """
    close = df["close"].astype(float)
    n = len(df)
    sig = np.zeros(n, dtype=int)

    if strategy_key == "sma_crossover":
        fast_p = int(params.get("fast", 20))
        slow_p = int(params.get("slow", 50))
        fast = close.rolling(fast_p).mean()
        slow = close.rolling(slow_p).mean()
        for i in range(1, n):
            if pd.isna(fast.iloc[i]) or pd.isna(slow.iloc[i]) or pd.isna(fast.iloc[i - 1]) or pd.isna(slow.iloc[i - 1]):
                continue
            if fast.iloc[i - 1] <= slow.iloc[i - 1] and fast.iloc[i] > slow.iloc[i]:
                sig[i] = 1
            elif fast.iloc[i - 1] >= slow.iloc[i - 1] and fast.iloc[i] < slow.iloc[i]:
                sig[i] = -1

    elif strategy_key == "ema_crossover":
        fast_p = int(params.get("fast", 12))
        slow_p = int(params.get("slow", 26))
        fast = close.ewm(span=fast_p, adjust=False).mean()
        slow = close.ewm(span=slow_p, adjust=False).mean()
        start_i = max(fast_p, slow_p)
        for i in range(start_i, n):
            if fast.iloc[i - 1] <= slow.iloc[i - 1] and fast.iloc[i] > slow.iloc[i]:
                sig[i] = 1
            elif fast.iloc[i - 1] >= slow.iloc[i - 1] and fast.iloc[i] < slow.iloc[i]:
                sig[i] = -1

    elif strategy_key == "rsi_reversion":
        period = int(params.get("period", 14))
        oversold = float(params.get("oversold", 30))
        overbought = float(params.get("overbought", 70))
        delta = close.diff()
        gain = delta.clip(lower=0).rolling(period).mean()
        loss = (-delta.clip(upper=0)).rolling(period).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))
        for i in range(period, n):
            if pd.isna(rsi.iloc[i]):
                continue
            if rsi.iloc[i] < oversold:
                sig[i] = 1
            elif rsi.iloc[i] > overbought:
                sig[i] = -1

    elif strategy_key == "macd_crossover":
        fast_p = int(params.get("fast", 12))
        slow_p = int(params.get("slow", 26))
        sig_p = int(params.get("signal", 9))
        ema_f = close.ewm(span=fast_p, adjust=False).mean()
        ema_s = close.ewm(span=slow_p, adjust=False).mean()
        macd = ema_f - ema_s
        macd_sig = macd.ewm(span=sig_p, adjust=False).mean()
        for i in range(slow_p + sig_p, n):
            if macd.iloc[i - 1] <= macd_sig.iloc[i - 1] and macd.iloc[i] > macd_sig.iloc[i]:
                sig[i] = 1
            elif macd.iloc[i - 1] >= macd_sig.iloc[i - 1] and macd.iloc[i] < macd_sig.iloc[i]:
                sig[i] = -1

    elif strategy_key == "bollinger_band":
        period = int(params.get("period", 20))
        std_mult = float(params.get("std_dev", 2.0))
        mid = close.rolling(period).mean()
        std = close.rolling(period).std(ddof=0)
        upper = mid + std_mult * std
        lower = mid - std_mult * std
        for i in range(period, n):
            if pd.isna(lower.iloc[i]) or pd.isna(upper.iloc[i]):
                continue
            if close.iloc[i] < lower.iloc[i]:
                sig[i] = 1
            elif close.iloc[i] > upper.iloc[i]:
                sig[i] = -1

    return sig

def run_backtest(
    symbol,
    strategy_key="sma_crossover",
    start_date=None,
    end_date=None,
    interval="1d",
    initial_capital=100000.0,
    position_size_pct=95.0,
    stop_loss_pct=0.0,
    target_pct=0.0,
    trailing_stop_pct=0.0,
    slippage_bps=10.0,
    include_charges=True,
    strategy_params=None,
    save_run=True,
    ohlcv_df=None,
    user_id=1,
    db_path=None,
):
    """
    Isolated historical strategy backtester. Never touches paper-trading account/holdings/orders.
    Signals generated on bar i close execute on bar i+1 Open (zero look-ahead bias).
    """
    sym = symbol.strip().upper()
    if strategy_key not in STRATEGIES:
        return {"ok": False, "error": f"Unknown strategy '{strategy_key}'."}

    capital = float(initial_capital)
    if capital <= 0:
        return {"ok": False, "error": "Starting capital must be positive."}

    pos_pct = max(5.0, min(100.0, float(position_size_pct or 95.0))) / 100.0
    sl_pct = max(0.0, float(stop_loss_pct or 0.0)) / 100.0
    tgt_pct = max(0.0, float(target_pct or 0.0)) / 100.0
    tsl_pct = max(0.0, float(trailing_stop_pct or 0.0)) / 100.0
    slip = max(0.0, float(slippage_bps or 0.0)) / 10000.0

    today = datetime.date.today()
    end_date = end_date or today.isoformat()
    start_date = start_date or (today - datetime.timedelta(days=365 * 2)).isoformat()

    merged_params = dict(STRATEGIES[strategy_key]["default_params"])
    if strategy_params:
        merged_params.update(strategy_params)

    if ohlcv_df is not None:
        df = ohlcv_df.copy().reset_index(drop=True)
        data_meta = {
            "symbol": sym,
            "source": "Provided Historical Series",
            "interval": interval,
            "bars": len(df),
            "start_actual": str(df["date"].iloc[0]) if not df.empty else start_date,
            "end_actual": str(df["date"].iloc[-1]) if not df.empty else end_date,
        }
    else:
        df, data_meta = fetch_backtest_ohlcv(sym, start_date, end_date, interval=interval, db_path=db_path)
        if df is None or df.empty:
            return {"ok": False, "error": data_meta.get("error", "No historical data available.")}

    if len(df) < 15:
        return {"ok": False, "error": f"Insufficient historical bars ({len(df)}). Need at least 15 bars."}

    signals = _generate_signals(df, strategy_key, merged_params)

    cash = capital
    qty = 0
    entry_price = 0.0
    entry_date = None
    entry_charges = 0.0
    peak_price_in_trade = 0.0
    total_charges = 0.0
    trades = []
    equity_curve = []

    first_close = float(df["close"].iloc[0])
    bh_shares = capital / first_close if first_close > 0 else 0.0

    for i in range(len(df)):
        row = df.iloc[i]
        dt = str(row["date"])
        op = float(row["open"])
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])

        # 1. Execute pending signal from PREVIOUS bar (i-1) at TODAY'S Open (no look-ahead bias)
        prev_sig = signals[i - 1] if i > 0 else 0
        if prev_sig == 1 and qty == 0 and op > 0:
            exec_p = round(op * (1.0 + slip), 2)
            alloc = cash * pos_pct
            buy_qty = int(alloc // exec_p)
            if buy_qty > 0:
                chg = calculate_charges(sym, "BUY", "CNC", buy_qty, exec_p, db_path=db_path)["total"] if include_charges else 0.0
                while buy_qty > 0 and (buy_qty * exec_p + chg) > cash:
                    buy_qty -= 1
                    chg = calculate_charges(sym, "BUY", "CNC", buy_qty, exec_p, db_path=db_path)["total"] if include_charges else 0.0
                if buy_qty > 0:
                    cash -= (buy_qty * exec_p + chg)
                    qty = buy_qty
                    entry_price = exec_p
                    entry_date = dt
                    entry_charges = chg
                    peak_price_in_trade = hi
                    total_charges += chg

        elif prev_sig == -1 and qty > 0 and op > 0:
            exec_p = round(op * (1.0 - slip), 2)
            chg = calculate_charges(sym, "SELL", "CNC", qty, exec_p, db_path=db_path)["total"] if include_charges else 0.0
            cash += (qty * exec_p - chg)
            total_charges += chg
            trade_chg = round(entry_charges + chg, 2)
            pnl = round((exec_p - entry_price) * qty - trade_chg, 2)
            pnl_pct = round((pnl / (entry_price * qty)) * 100.0, 2) if entry_price * qty > 0 else 0.0
            trades.append({
                "entry_date": entry_date, "exit_date": dt,
                "entry_price": entry_price, "exit_price": exec_p,
                "qty": qty, "charges": trade_chg, "pnl": pnl, "pnl_pct": pnl_pct,
                "exit_reason": "SIGNAL_EXIT"
            })
            qty = 0

        # 2. Intraday/Bar Stop-Loss, Trailing Stop-Loss, and Target checks if holding
        if qty > 0:
            if hi > peak_price_in_trade:
                peak_price_in_trade = hi

            exit_trigger_price = None
            exit_reason = None

            # Conservative order: check Stop-Loss / Trailing SL before Target on the same bar
            sl_level = entry_price * (1.0 - sl_pct) if sl_pct > 0 else 0.0
            tsl_level = peak_price_in_trade * (1.0 - tsl_pct) if tsl_pct > 0 else 0.0
            eff_sl = max(sl_level, tsl_level)

            if eff_sl > 0 and lo <= eff_sl:
                exit_trigger_price = min(op, eff_sl) if op < eff_sl else eff_sl
                exit_reason = "TRAILING_SL" if (tsl_level >= sl_level and tsl_pct > 0) else "STOP_LOSS"
            elif tgt_pct > 0 and hi >= entry_price * (1.0 + tgt_pct):
                exit_trigger_price = entry_price * (1.0 + tgt_pct)
                exit_reason = "TARGET_HIT"

            if exit_trigger_price is not None:
                exec_p = round(exit_trigger_price * (1.0 - slip), 2)
                chg = calculate_charges(sym, "SELL", "CNC", qty, exec_p, db_path=db_path)["total"] if include_charges else 0.0
                cash += (qty * exec_p - chg)
                total_charges += chg
                trade_chg = round(entry_charges + chg, 2)
                pnl = round((exec_p - entry_price) * qty - trade_chg, 2)
                pnl_pct = round((pnl / (entry_price * qty)) * 100.0, 2) if entry_price * qty > 0 else 0.0
                trades.append({
                    "entry_date": entry_date, "exit_date": dt,
                    "entry_price": entry_price, "exit_price": exec_p,
                    "qty": qty, "charges": trade_chg, "pnl": pnl, "pnl_pct": pnl_pct,
                    "exit_reason": exit_reason
                })
                qty = 0

        # Mark-to-market equity at bar close
        eq = round(cash + qty * cl, 2)
        bh_eq = round(bh_shares * cl, 2)
        equity_curve.append({"date": dt, "equity": eq, "benchmark": bh_eq})

    # Close any open position at final bar close for complete P&L accounting
    if qty > 0:
        last_row = df.iloc[-1]
        exec_p = round(float(last_row["close"]) * (1.0 - slip), 2)
        chg = calculate_charges(sym, "SELL", "CNC", qty, exec_p, db_path=db_path)["total"] if include_charges else 0.0
        cash += (qty * exec_p - chg)
        total_charges += chg
        trade_chg = round(entry_charges + chg, 2)
        pnl = round((exec_p - entry_price) * qty - trade_chg, 2)
        pnl_pct = round((pnl / (entry_price * qty)) * 100.0, 2) if entry_price * qty > 0 else 0.0
        trades.append({
            "entry_date": entry_date, "exit_date": str(last_row["date"]),
            "entry_price": entry_price, "exit_price": exec_p,
            "qty": qty, "charges": trade_chg, "pnl": pnl, "pnl_pct": pnl_pct,
            "exit_reason": "END_OF_TEST"
        })
        qty = 0
        equity_curve[-1]["equity"] = round(cash, 2)

    final_equity = equity_curve[-1]["equity"]
    total_return_pct = round(((final_equity - capital) / capital) * 100.0, 2)
    bh_final = equity_curve[-1]["benchmark"]
    bh_return_pct = round(((bh_final - capital) / capital) * 100.0, 2)

    d_start = datetime.date.fromisoformat(equity_curve[0]["date"])
    d_end = datetime.date.fromisoformat(equity_curve[-1]["date"])
    elapsed_days = max(1, (d_end - d_start).days)
    cagr_pct = calculate_cagr(capital, final_equity, elapsed_days)

    # Equity & Drawdown Curves
    eq_vals = [p["equity"] for p in equity_curve]
    max_dd, _ = calculate_drawdown(eq_vals)
    drawdown_curve = []
    peak = eq_vals[0]
    for p in equity_curve:
        if p["equity"] > peak:
            peak = p["equity"]
        dd = round(((p["equity"] - peak) / peak) * 100.0, 2) if peak > 0 else 0.0
        drawdown_curve.append({"date": p["date"], "drawdown_pct": dd})

    # Trade statistics
    num_trades = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    win_rate = round((len(wins) / num_trades) * 100.0, 2) if num_trades else 0.0
    avg_win = round(float(np.mean(wins)), 2) if wins else 0.0
    avg_loss = round(float(np.mean(losses)), 2) if losses else 0.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.99 if gross_profit > 0 else 0.0)
    expectancy = round((win_rate / 100.0) * avg_win + (1.0 - win_rate / 100.0) * avg_loss, 2) if num_trades else 0.0

    metrics = {
        "initial_capital": capital,
        "final_equity": final_equity,
        "net_profit": round(final_equity - capital, 2),
        "total_return_pct": total_return_pct,
        "benchmark_return_pct": bh_return_pct,
        "excess_return_pct": round(total_return_pct - bh_return_pct, 2),
        "cagr_pct": cagr_pct,
        "max_drawdown_pct": max_dd,
        "num_trades": num_trades,
        "win_rate_pct": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "total_charges_paid": round(total_charges, 2),
        "elapsed_days": elapsed_days,
    }

    run_params = {
        "symbol": sym,
        "strategy_key": strategy_key,
        "start_date": start_date,
        "end_date": end_date,
        "interval": interval,
        "initial_capital": capital,
        "position_size_pct": round(pos_pct * 100.0, 1),
        "stop_loss_pct": round(sl_pct * 100.0, 2),
        "target_pct": round(tgt_pct * 100.0, 2),
        "trailing_stop_pct": round(tsl_pct * 100.0, 2),
        "slippage_bps": float(slippage_bps),
        "include_charges": bool(include_charges),
        "strategy_params": merged_params,
    }

    run_id = None
    if save_run:
        with db_transaction(db_path) as conn:
            cur = conn.execute(
                """INSERT INTO backtest_runs (user_id, symbol, strategy, params_json, metrics_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, sym, strategy_key, json.dumps(run_params), json.dumps(metrics), utc_now_iso()),
            )
            run_id = cur.lastrowid
            for tr in trades:
                conn.execute(
                    """INSERT INTO backtest_trades (run_id, entry_date, exit_date, entry_price, exit_price, qty, charges, pnl, pnl_pct, exit_reason)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (run_id, tr["entry_date"], tr["exit_date"], tr["entry_price"], tr["exit_price"], tr["qty"], tr["charges"], tr["pnl"], tr["pnl_pct"], tr["exit_reason"]),
                )

    # Downsample curves to max 250 points for smooth charting
    step = max(1, len(equity_curve) // 250)
    eq_sampled = equity_curve[::step]
    dd_sampled = drawdown_curve[::step]
    if eq_sampled and eq_sampled[-1] != equity_curve[-1]:
        eq_sampled.append(equity_curve[-1])
        dd_sampled.append(drawdown_curve[-1])

    return {
        "ok": True,
        "run_id": run_id,
        "params": run_params,
        "metrics": metrics,
        "data_meta": data_meta,
        "equity_curve": eq_sampled,
        "drawdown_curve": dd_sampled,
        "trades": trades,
        "safeguards": [
            "No look-ahead bias: signals computed on bar close execute on the next bar's Open.",
            "Split & dividend-adjusted prices used via yfinance auto_adjust=True.",
            "Groww CNC equity charges and configurable slippage are deducted from every trade.",
            "Paper-trading account cash, holdings, and orders are completely isolated and untouched.",
        ],
        "disclaimer": "A backtest is a historical simulation, NOT a prediction or guarantee of future returns. Real-world liquidity, partial fills, and market impact can differ.",
    }

def list_backtest_runs(user_id=1, db_path=None):
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM backtest_runs WHERE user_id=? ORDER BY id DESC LIMIT 50", (user_id,)).fetchall()
        out = []
        for r in rows:
            out.append({
                "id": r["id"],
                "symbol": r["symbol"],
                "strategy": r["strategy"],
                "params": json.loads(r["params_json"]),
                "metrics": json.loads(r["metrics_json"]),
                "created_at": r["created_at"],
            })
        return out
    finally:
        conn.close()

def get_backtest_run_detail(run_id, user_id=1, db_path=None):
    conn = get_connection(db_path)
    try:
        r = conn.execute("SELECT * FROM backtest_runs WHERE id=? AND user_id=?", (run_id, user_id)).fetchone()
        if not r:
            return None
        trades = [dict(t) for t in conn.execute("SELECT * FROM backtest_trades WHERE run_id=? ORDER BY id ASC", (run_id,)).fetchall()]
        return {
            "id": r["id"],
            "symbol": r["symbol"],
            "strategy": r["strategy"],
            "params": json.loads(r["params_json"]),
            "metrics": json.loads(r["metrics_json"]),
            "trades": trades,
            "created_at": r["created_at"],
        }
    finally:
        conn.close()

def delete_backtest_run(run_id, user_id=1, db_path=None):
    with db_transaction(db_path) as conn:
        conn.execute("DELETE FROM backtest_runs WHERE id=? AND user_id=?", (run_id, user_id))
    return True, "Backtest run deleted."

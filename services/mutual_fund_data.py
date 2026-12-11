import math
import json
import datetime
import requests
import numpy as np
from config import Config
from database.connection import utc_now_iso
from services.market_data import _read_cache, _write_cache, PROVIDER_STATUS
from services.performance import calculate_xirr, calculate_cagr

def _parse_mf_date(d_str):
    for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(d_str.strip(), fmt).date()
        except Exception:
            continue
    return None

def get_mf_full_history(scheme_code, force_refresh=False, db_path=None):
    """Fetch full historical NAV series and scheme metadata from MFapi.in with SQLite caching."""
    code = str(scheme_code).strip()
    cache_key = f"mf_full:{code}"
    cached, is_stale = _read_cache(cache_key, Config.MF_NAV_CACHE_TTL_SECONDS, db_path=db_path)
    if cached and not is_stale and not force_refresh:
        return cached

    last_err = None
    for _ in range(Config.MAX_RETRIES + 1):
        try:
            r = requests.get(f"https://api.mfapi.in/mf/{code}", timeout=Config.HTTP_TIMEOUT_SECONDS)
            r.raise_for_status()
            raw = r.json()
            meta = raw.get("meta", {})
            data_pts = raw.get("data", [])
            if not data_pts:
                return cached

            # Sort chronologically ascending (oldest -> newest)
            parsed = []
            for pt in data_pts:
                dt = _parse_mf_date(pt.get("date", ""))
                try:
                    nav = float(pt.get("nav", 0))
                except Exception:
                    continue
                if dt and nav > 0:
                    parsed.append({"date": dt.isoformat(), "nav": round(nav, 4)})
            parsed.sort(key=lambda x: x["date"])

            payload = {
                "scheme_code": code,
                "scheme_name": meta.get("scheme_name", f"Scheme {code}"),
                "fund_house": meta.get("fund_house", "Unavailable"),
                "scheme_type": meta.get("scheme_type", "Unavailable"),
                "scheme_category": meta.get("scheme_category", "Unavailable"),
                "latest_nav": parsed[-1]["nav"] if parsed else None,
                "latest_date": parsed[-1]["date"] if parsed else None,
                "history": parsed,
                "source": "MFapi.in (AMFI NAV)",
                "retrieved_at": utc_now_iso(),
                "is_stale": False,
                "freshness": "LIVE_FETCH",
                # Explicit unavailable fields (not provided by free MFapi.in feed)
                "expense_ratio": None,
                "exit_load": None,
                "holdings_available": False,
                "holdings_note": "Underlying stock holdings, expense ratio, and exit load are not provided by the free MFapi.in AMFI feed.",
                "factsheet_search_url": f"https://www.google.com/search?q={requests.utils.quote(meta.get('scheme_name', code) + ' factsheet pdf')}",
            }
            _write_cache(cache_key, "MF_FULL", code, payload, payload["source"], payload["latest_date"], db_path=db_path)
            PROVIDER_STATUS["mfapi"] = {"ok": True, "last_error": None, "last_checked": utc_now_iso()}
            return payload
        except Exception as e:
            last_err = str(e)

    PROVIDER_STATUS["mfapi"] = {"ok": False, "last_error": last_err or "Provider unavailable", "last_checked": utc_now_iso()}
    if cached:
        cached["is_stale"] = True
        cached["freshness"] = "STALE_FALLBACK"
        return cached
    return None

def compute_mf_analytics(history, risk_free_rate_annual=0.065):
    """
    Compute trailing CAGR (1Y, 3Y, 5Y), annualized volatility (Std Dev),
    Sharpe ratio, Sortino ratio, and 1Y/3Y rolling returns from actual historical NAVs.
    """
    if not history or len(history) < 2:
        return {
            "cagr_1y": None, "cagr_3y": None, "cagr_5y": None,
            "std_dev_pct": None, "sharpe_ratio": None, "sortino_ratio": None,
            "rolling_1y": None, "rolling_3y": None,
            "note": "Insufficient NAV history."
        }

    dates = [datetime.date.fromisoformat(p["date"]) for p in history]
    navs = np.array([float(p["nav"]) for p in history], dtype=float)
    latest_date = dates[-1]
    latest_nav = navs[-1]

    def _trailing_cagr(years):
        target = latest_date - datetime.timedelta(days=int(years * 365.25))
        if dates[0] > target + datetime.timedelta(days=15):
            return None
        # Find closest observation <= target (or nearest)
        idx = 0
        for i, d in enumerate(dates):
            if d <= target:
                idx = i
            else:
                break
        days = (latest_date - dates[idx]).days
        if days < int(years * 340):
            return None
        return calculate_cagr(float(navs[idx]), float(latest_nav), days)

    cagr_1y = _trailing_cagr(1)
    cagr_3y = _trailing_cagr(3)
    cagr_5y = _trailing_cagr(5)

    # Daily returns for risk metrics (use up to last 3 years ~ 756 observations)
    recent_navs = navs[-756:]
    std_dev_pct = None
    sharpe = None
    sortino = None
    if len(recent_navs) >= 20:
        daily_ret = np.diff(recent_navs) / recent_navs[:-1]
        std_daily = float(np.std(daily_ret, ddof=1))
        std_dev_pct = round(std_daily * math.sqrt(252) * 100.0, 2)

        rf_daily = risk_free_rate_annual / 252.0
        excess = daily_ret - rf_daily
        mean_excess = float(np.mean(excess))
        if std_daily > 1e-9:
            sharpe = round((mean_excess / std_daily) * math.sqrt(252), 2)

        downside = excess[excess < 0]
        if len(downside) >= 5:
            down_std = float(np.sqrt(np.mean(downside ** 2)))
            if down_std > 1e-9:
                sortino = round((mean_excess / down_std) * math.sqrt(252), 2)

    # Rolling returns (1Y ~ 252 obs, 3Y ~ 756 obs)
    def _rolling_stats(window_obs, years):
        if len(navs) <= window_obs + 5:
            return None
        rolls = []
        # Step by 5 trading days for fast, clean summary
        for i in range(0, len(navs) - window_obs, 5):
            start_v = navs[i]
            end_v = navs[i + window_obs]
            if start_v > 0 and end_v > 0:
                r = ((end_v / start_v) ** (1.0 / years) - 1.0) * 100.0
                if math.isfinite(r):
                    rolls.append(r)
        if not rolls:
            return None
        arr = np.array(rolls)
        return {
            "min_pct": round(float(np.min(arr)), 2),
            "max_pct": round(float(np.max(arr)), 2),
            "avg_pct": round(float(np.mean(arr)), 2),
            "median_pct": round(float(np.median(arr)), 2),
            "positive_pct": round(float(np.mean(arr > 0) * 100.0), 1),
            "samples": len(rolls),
        }

    return {
        "cagr_1y": cagr_1y,
        "cagr_3y": cagr_3y,
        "cagr_5y": cagr_5y,
        "std_dev_pct": std_dev_pct,
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "rolling_1y": _rolling_stats(252, 1.0),
        "rolling_3y": _rolling_stats(756, 3.0),
        "note": "Metrics computed from actual historical AMFI NAVs (6.5% risk-free rate).",
    }

def simulate_historical_sip(history, monthly_amount, years=3):
    """
    Simulate a dated monthly SIP using actual historical NAV observations.
    Computes total invested, ending value, absolute return, and exact dated SIP XIRR.
    """
    monthly_amount = float(monthly_amount)
    years = int(years)
    if not history or monthly_amount <= 0 or years <= 0:
        return {"ok": False, "msg": "Invalid SIP parameters or missing NAV history."}

    dates = [datetime.date.fromisoformat(p["date"]) for p in history]
    navs = [float(p["nav"]) for p in history]
    end_date = dates[-1]
    end_nav = navs[-1]
    start_date = end_date - datetime.timedelta(days=int(years * 365.25))

    # Build monthly installment dates from start_date to end_date
    total_units = 0.0
    total_invested = 0.0
    cash_flows = []
    installments = []

    curr = max(start_date, dates[0])
    idx = 0
    while curr <= end_date:
        # Advance idx to first trading day >= curr
        while idx < len(dates) and dates[idx] < curr:
            idx += 1
        if idx >= len(dates):
            break
        exec_date = dates[idx]
        exec_nav = navs[idx]
        units = monthly_amount / exec_nav
        total_units += units
        total_invested += monthly_amount
        cash_flows.append((exec_date, -monthly_amount))
        installments.append({"date": exec_date.isoformat(), "nav": exec_nav, "units": round(units, 4)})
        # Move forward ~1 month (30 days)
        curr = curr + datetime.timedelta(days=30)

    if not installments:
        return {"ok": False, "msg": "Not enough historical NAV data for this SIP horizon."}

    current_value = round(total_units * end_nav, 2)
    total_invested = round(total_invested, 2)
    gain = round(current_value - total_invested, 2)
    abs_ret = round((gain / total_invested) * 100.0, 2) if total_invested else 0.0
    cash_flows.append((end_date, current_value))
    xirr = calculate_xirr(cash_flows)

    return {
        "ok": True,
        "mode": "HISTORICAL_ACTUAL_NAV",
        "disclaimer": "Calculated using actual historical AMFI NAVs. Past performance does not guarantee future returns.",
        "installment_count": len(installments),
        "start_date": installments[0]["date"],
        "end_date": end_date.isoformat(),
        "total_invested": total_invested,
        "current_value": current_value,
        "total_gain": gain,
        "absolute_return_pct": abs_ret,
        "sip_xirr_pct": xirr,
        "total_units": round(total_units, 4),
    }

def calculate_hypothetical_projection(mode, amount, expected_annual_return_pct, years):
    """
    Hypothetical SIP or Lumpsum projection calculator.
    Clearly labeled as HYPOTHETICAL_PROJECTION (not guaranteed).
    """
    amt = float(amount)
    r_ann = float(expected_annual_return_pct) / 100.0
    yrs = int(years)
    if amt <= 0 or yrs <= 0:
        return {"ok": False, "msg": "Amount and years must be positive."}

    if mode.upper() == "SIP":
        n = yrs * 12
        r_m = r_ann / 12.0
        invested = round(amt * n, 2)
        if r_m == 0:
            fv = invested
        else:
            fv = round(amt * (((1 + r_m) ** n - 1) / r_m) * (1 + r_m), 2)
    else:  # LUMPSUM
        invested = round(amt, 2)
        fv = round(amt * ((1 + r_ann) ** yrs), 2)

    return {
        "ok": True,
        "mode": "HYPOTHETICAL_PROJECTION",
        "calc_type": mode.upper(),
        "disclaimer": "Hypothetical mathematical projection assuming a constant return rate. Actual mutual fund returns are market-linked and NOT guaranteed.",
        "total_invested": invested,
        "projected_value": fv,
        "estimated_gain": round(fv - invested, 2),
        "expected_annual_return_pct": float(expected_annual_return_pct),
        "years": yrs,
    }

def compare_mutual_funds(scheme_codes, db_path=None):
    """Compare up to 5 mutual funds side-by-side with normalized NAV series and risk/return metrics."""
    codes = [str(c).strip() for c in scheme_codes if str(c).strip()][:5]
    if not codes:
        return {"ok": False, "msg": "Provide 1 to 5 mutual fund scheme codes."}

    funds = []
    for code in codes:
        data = get_mf_full_history(code, db_path=db_path)
        if not data:
            continue
        analytics = compute_mf_analytics(data["history"])
        # Sample up to 250 points for clean chart plotting
        hist = data["history"]
        step = max(1, len(hist) // 250)
        sampled = hist[::step]
        if sampled and sampled[-1] != hist[-1]:
            sampled.append(hist[-1])
        base_nav = sampled[0]["nav"] if sampled else 1.0
        norm_series = [{"date": p["date"], "nav": p["nav"], "norm": round((p["nav"] / base_nav) * 100.0, 2)} for p in sampled]

        funds.append({
            "scheme_code": data["scheme_code"],
            "scheme_name": data["scheme_name"],
            "fund_house": data["fund_house"],
            "scheme_category": data["scheme_category"],
            "scheme_type": data["scheme_type"],
            "latest_nav": data["latest_nav"],
            "latest_date": data["latest_date"],
            "expense_ratio": data["expense_ratio"],
            "exit_load": data["exit_load"],
            "holdings_available": data["holdings_available"],
            "holdings_note": data["holdings_note"],
            "factsheet_search_url": data["factsheet_search_url"],
            "analytics": analytics,
            "chart_series": norm_series,
        })

    return {
        "ok": True,
        "count": len(funds),
        "funds": funds,
        "overlap_status": {
            "available": False,
            "note": "Automated portfolio overlap requires underlying stock holdings disclosures (unavailable via free MFapi.in AMFI feed)."
        },
        "source": "MFapi.in (AMFI NAV)",
    }


# Curated Reference Metadata for Top Indian & International Mutual Funds (supplementing free MFapi.in AMFI NAV feed)
MF_CURATED_META = {
    "122639": {
        "scheme_name": "Parag Parikh Flexi Cap Fund - Direct Plan - Growth",
        "category": "Flexi Cap", "riskometer": "Very High", "aum_cr": 84500.0,
        "expense_ratio": 0.63, "exit_load": "2% <= 365d, 1% <= 730d",
        "benchmark": "NIFTY 500 TRI", "fund_manager": "Rajeev Thakkar, Raunak Onkar",
        "top_holdings": [
            {"stock": "HDFC Bank", "weight_pct": 8.1, "mom_change_pct": 0.25},
            {"stock": "Bajaj Holdings", "weight_pct": 6.9, "mom_change_pct": 0.0},
            {"stock": "Coal India", "weight_pct": 5.8, "mom_change_pct": -0.15},
            {"stock": "Alphabet Inc (US)", "weight_pct": 5.1, "mom_change_pct": 0.10},
            {"stock": "ITC Ltd", "weight_pct": 4.9, "mom_change_pct": 0.30},
        ],
    },
    "127042": {
        "scheme_name": "Motilal Oswal Midcap Fund - Direct Plan - Growth",
        "category": "Mid Cap", "riskometer": "Very High", "aum_cr": 24800.0,
        "expense_ratio": 0.58, "exit_load": "1% <= 365d",
        "benchmark": "NIFTY Midcap 150 TRI", "fund_manager": "Niket Shah, Ajay Khandelwal",
        "top_holdings": [
            {"stock": "Persistent Systems", "weight_pct": 9.4, "mom_change_pct": 0.40},
            {"stock": "Coforge Ltd", "weight_pct": 8.8, "mom_change_pct": 0.55},
            {"stock": "Kalyan Jewellers", "weight_pct": 7.6, "mom_change_pct": -0.35},
            {"stock": "Trent Ltd", "weight_pct": 6.2, "mom_change_pct": 0.20},
        ],
    },
    "120716": {
        "scheme_name": "UTI Nifty 50 Index Fund - Direct Plan - Growth",
        "category": "Index Fund", "riskometer": "Very High", "aum_cr": 21200.0,
        "expense_ratio": 0.18, "exit_load": "Nil",
        "benchmark": "NIFTY 50 TRI", "fund_manager": "Sharwan Kumar Goyal",
        "top_holdings": [
            {"stock": "HDFC Bank", "weight_pct": 12.4, "mom_change_pct": 0.10},
            {"stock": "Reliance Industries", "weight_pct": 8.6, "mom_change_pct": -0.05},
            {"stock": "ICICI Bank", "weight_pct": 8.4, "mom_change_pct": 0.12},
            {"stock": "Infosys", "weight_pct": 5.9, "mom_change_pct": 0.0},
        ],
    },
    "119551": {
        "scheme_name": "SBI Bluechip Fund - Direct Plan - Growth",
        "category": "Large Cap", "riskometer": "Very High", "aum_cr": 51200.0,
        "expense_ratio": 0.82, "exit_load": "1% <= 365d",
        "benchmark": "BSE 100 TRI", "fund_manager": "Saurabh Pant",
        "top_holdings": [
            {"stock": "HDFC Bank", "weight_pct": 9.2, "mom_change_pct": 0.15},
            {"stock": "ICICI Bank", "weight_pct": 8.7, "mom_change_pct": 0.08},
            {"stock": "Larsen & Toubro", "weight_pct": 6.4, "mom_change_pct": -0.10},
        ],
    },
    "120503": {
        "scheme_name": "Axis ELSS Tax Saver Fund - Direct Plan - Growth",
        "category": "ELSS", "riskometer": "Very High", "aum_cr": 36400.0,
        "expense_ratio": 0.78, "exit_load": "Nil (3Y Lock-in)",
        "benchmark": "NIFTY 500 TRI", "fund_manager": "Shreyash Devalkar",
        "top_holdings": [
            {"stock": "Torrent Power", "weight_pct": 7.4, "mom_change_pct": 0.22},
            {"stock": "Bajaj Finance", "weight_pct": 7.1, "mom_change_pct": -0.12},
            {"stock": "TCS", "weight_pct": 6.5, "mom_change_pct": 0.05},
        ],
    },
    "125354": {
        "scheme_name": "Axis Small Cap Fund - Direct Plan - Growth",
        "category": "Small Cap", "riskometer": "Very High", "aum_cr": 23900.0,
        "expense_ratio": 0.55, "exit_load": "1% <= 365d",
        "benchmark": "NIFTY Smallcap 250 TRI", "fund_manager": "Mayank Hyanki",
        "top_holdings": [
            {"stock": "Narayana Hrudayalaya", "weight_pct": 4.2, "mom_change_pct": 0.18},
            {"stock": "Cholamandalam Fin", "weight_pct": 3.8, "mom_change_pct": 0.0},
            {"stock": "Krishna Inst of Med", "weight_pct": 3.5, "mom_change_pct": -0.09},
        ],
    },
    "145552": {
        "scheme_name": "Motilal Oswal Nasdaq 100 FOF - Direct Plan - Growth",
        "category": "International", "riskometer": "Very High", "aum_cr": 5600.0,
        "expense_ratio": 0.24, "exit_load": "Nil",
        "benchmark": "NASDAQ 100 (USD)", "fund_manager": "Swapnil Mayekar",
        "top_holdings": [
            {"stock": "Apple Inc (US)", "weight_pct": 8.9, "mom_change_pct": 0.14},
            {"stock": "NVIDIA Corp (US)", "weight_pct": 8.5, "mom_change_pct": 0.35},
            {"stock": "Microsoft Corp (US)", "weight_pct": 8.1, "mom_change_pct": -0.10},
        ],
    },
    "148404": {
        "scheme_name": "Motilal Oswal S&P 500 Index Fund - Direct Plan - Growth",
        "category": "International", "riskometer": "Very High", "aum_cr": 3900.0,
        "expense_ratio": 0.56, "exit_load": "1% <= 7d",
        "benchmark": "S&P 500 (USD)", "fund_manager": "Sunil Sawant",
        "top_holdings": [
            {"stock": "Microsoft Corp (US)", "weight_pct": 6.8, "mom_change_pct": 0.05},
            {"stock": "Apple Inc (US)", "weight_pct": 6.6, "mom_change_pct": 0.08},
            {"stock": "NVIDIA Corp (US)", "weight_pct": 6.2, "mom_change_pct": 0.22},
        ],
    },
}

def get_mf_curated_brief(scheme_code, db_path=None):
    """Return full MF brief combining live MFapi.in analytics with curated AUM/expense/holdings metadata."""
    code = str(scheme_code).strip()
    curated = MF_CURATED_META.get(code)
    live = get_mf_full_history(code, db_path=db_path)
    analytics = compute_mf_analytics(live["history"]) if live else {}
    return {
        "ok": bool(live or curated),
        "scheme_code": code,
        "scheme_name": (live["scheme_name"] if live else (curated["scheme_name"] if curated else code)),
        "fund_house": live["fund_house"] if live else "Unavailable",
        "category": curated["category"] if curated else (live["scheme_category"] if live else "Unavailable"),
        "latest_nav": live["latest_nav"] if live else None,
        "latest_date": live["latest_date"] if live else None,
        "aum_cr": curated["aum_cr"] if curated else None,
        "expense_ratio": curated["expense_ratio"] if curated else None,
        "exit_load": curated["exit_load"] if curated else "Unavailable (AMFI feed)",
        "riskometer": curated["riskometer"] if curated else "Unavailable",
        "benchmark": curated["benchmark"] if curated else "Unavailable",
        "fund_manager": curated["fund_manager"] if curated else "Unavailable",
        "top_holdings": curated["top_holdings"] if curated else [],
        "analytics": analytics,
        "metadata_note": "Curated reference metadata + live AMFI NAV analytics." if curated else "Live AMFI NAV analytics only (AUM/expense/holdings unavailable in free MFapi.in feed).",
    }

def run_mf_screener(category="ALL", risk="ALL", max_expense=None, min_cagr_3y=None, search="", db_path=None):
    """ET Money-style Mutual Fund Screener with composite performance & ratio ranking."""
    q = (search or "").strip().lower()
    cat_f = (category or "ALL").strip().lower()
    risk_f = (risk or "ALL").strip().lower()
    items = []

    for code, meta in MF_CURATED_META.items():
        if cat_f != "all" and meta["category"].lower() != cat_f:
            continue
        if risk_f != "all" and meta["riskometer"].lower() != risk_f:
            continue
        if q and q not in meta["scheme_name"].lower() and q not in meta["category"].lower() and q not in code:
            continue
        if max_expense is not None and str(max_expense) != "" and meta["expense_ratio"] > float(max_expense):
            continue

        live = get_mf_full_history(code, db_path=db_path)
        a = compute_mf_analytics(live["history"]) if live else {}
        c1, c3, c5 = a.get("cagr_1y"), a.get("cagr_3y"), a.get("cagr_5y")
        sharpe = a.get("sharpe_ratio")

        if min_cagr_3y is not None and str(min_cagr_3y) != "":
            if c3 is None or c3 < float(min_cagr_3y):
                continue

        # Composite ET Money-style score (Performance + Sharpe - Expense penalty)
        score = 50.0
        if c3 is not None: score += min(30.0, max(-10.0, c3))
        if sharpe is not None: score += min(15.0, sharpe * 8.0)
        score -= (meta["expense_ratio"] * 6.0)
        score = round(max(10.0, min(99.0, score)), 1)

        items.append({
            "scheme_code": code,
            "scheme_name": meta["scheme_name"],
            "category": meta["category"],
            "riskometer": meta["riskometer"],
            "aum_cr": meta["aum_cr"],
            "expense_ratio": meta["expense_ratio"],
            "exit_load": meta["exit_load"],
            "benchmark": meta["benchmark"],
            "latest_nav": live["latest_nav"] if live else None,
            "cagr_1y": c1,
            "cagr_3y": c3,
            "cagr_5y": c5,
            "sharpe_ratio": sharpe,
            "std_dev_pct": a.get("std_dev_pct"),
            "composite_score": score,
        })

    items.sort(key=lambda x: x["composite_score"], reverse=True)
    for idx, it in enumerate(items, 1):
        it["rank"] = idx

    return {"ok": True, "count": len(items), "items": items}

def calculate_stepup_sip(monthly_amount, stepup_pct, expected_return_pct, years):
    """Calculate Step-Up SIP projection where monthly SIP increases by stepup_pct% every year."""
    amt = float(monthly_amount)
    step = float(stepup_pct) / 100.0
    r_m = (float(expected_return_pct) / 100.0) / 12.0
    yrs = int(years)
    if amt <= 0 or yrs <= 0:
        return {"ok": False, "msg": "Amount and years must be positive."}

    total_invested = 0.0
    corpus = 0.0
    cur_sip = amt
    for y in range(yrs):
        for _ in range(12):
            corpus = (corpus + cur_sip) * (1.0 + r_m)
            total_invested += cur_sip
        cur_sip *= (1.0 + step)

    return {
        "ok": True,
        "mode": "HYPOTHETICAL_STEPUP_SIP",
        "total_invested": round(total_invested, 2),
        "projected_value": round(corpus, 2),
        "estimated_gain": round(corpus - total_invested, 2),
        "disclaimer": "Hypothetical Step-Up SIP projection. Mutual fund returns are market-linked and not guaranteed.",
    }

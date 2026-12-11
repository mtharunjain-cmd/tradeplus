import json
import math
import datetime
import numpy as np
from config import Config
from database.connection import get_connection, db_transaction, utc_now_iso
from services.market_data import _read_cache, _write_cache

try:
    import yfinance as yf
    import pandas as pd
except ImportError:
    yf = None
    pd = None

# Default Indian NSE/BSE large & mid-cap screening universe (expandable via custom symbols)
DEFAULT_UNIVERSE = [
    {"symbol": "RELIANCE.NS", "name": "Reliance Industries", "exchange": "NSE", "sector": "Energy & Conglomerate"},
    {"symbol": "TCS.NS", "name": "Tata Consultancy Services", "exchange": "NSE", "sector": "IT Services"},
    {"symbol": "HDFCBANK.NS", "name": "HDFC Bank", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "INFY.NS", "name": "Infosys", "exchange": "NSE", "sector": "IT Services"},
    {"symbol": "ICICIBANK.NS", "name": "ICICI Bank", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "SBIN.NS", "name": "State Bank of India", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "ITC.NS", "name": "ITC Limited", "exchange": "NSE", "sector": "FMCG"},
    {"symbol": "HINDUNILVR.NS", "name": "Hindustan Unilever", "exchange": "NSE", "sector": "FMCG"},
    {"symbol": "BHARTIARTL.NS", "name": "Bharti Airtel", "exchange": "NSE", "sector": "Telecom"},
    {"symbol": "LT.NS", "name": "Larsen & Toubro", "exchange": "NSE", "sector": "Infrastructure"},
    {"symbol": "BAJFINANCE.NS", "name": "Bajaj Finance", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "TATAMOTORS.NS", "name": "Tata Motors", "exchange": "NSE", "sector": "Automobile"},
    {"symbol": "MARUTI.NS", "name": "Maruti Suzuki", "exchange": "NSE", "sector": "Automobile"},
    {"symbol": "SUNPHARMA.NS", "name": "Sun Pharma", "exchange": "NSE", "sector": "Pharma & Healthcare"},
    {"symbol": "WIPRO.NS", "name": "Wipro", "exchange": "NSE", "sector": "IT Services"},
    {"symbol": "HCLTECH.NS", "name": "HCL Technologies", "exchange": "NSE", "sector": "IT Services"},
    {"symbol": "KOTAKBANK.NS", "name": "Kotak Mahindra Bank", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "AXISBANK.NS", "name": "Axis Bank", "exchange": "NSE", "sector": "Banking & Finance"},
    {"symbol": "M&M.NS", "name": "Mahindra & Mahindra", "exchange": "NSE", "sector": "Automobile"},
    {"symbol": "ZOMATO.NS", "name": "Eternal (Zomato)", "exchange": "NSE", "sector": "Consumer Tech"},
]

PREBUILT_SCREENS = {
    "quality": {
        "name": "Quality Companies",
        "description": "High ROE (>15%), healthy operating margin (>15%), and low debt/equity (<1.0).",
        "logic": "AND",
        "rules": [
            {"field": "roe", "op": ">=", "value": 15.0},
            {"field": "operating_margin", "op": ">=", "value": 15.0},
            {"field": "debt_to_equity", "op": "<=", "value": 1.0},
        ],
    },
    "growth": {
        "name": "Growth Companies",
        "description": "Strong sales growth (>10%) and profit growth (>12%).",
        "logic": "AND",
        "rules": [
            {"field": "sales_growth", "op": ">=", "value": 10.0},
            {"field": "profit_growth", "op": ">=", "value": 12.0},
        ],
    },
    "value": {
        "name": "Value Candidates",
        "description": "Reasonable P/E (<25) and P/B (<4) with positive ROE (>10%).",
        "logic": "AND",
        "rules": [
            {"field": "pe", "op": "<=", "value": 25.0},
            {"field": "pb", "op": "<=", "value": 4.0},
            {"field": "roe", "op": ">=", "value": 10.0},
        ],
    },
    "momentum": {
        "name": "Momentum Candidates",
        "description": "Positive 3M (>5%) and 6M (>10%) returns with RSI between 50 and 75.",
        "logic": "AND",
        "rules": [
            {"field": "return_3m", "op": ">=", "value": 5.0},
            {"field": "return_6m", "op": ">=", "value": 10.0},
            {"field": "rsi_14", "op": ">=", "value": 50.0},
        ],
    },
    "low_debt": {
        "name": "Low-Debt Companies",
        "description": "Conservative balance sheet with Debt/Equity <= 0.5.",
        "logic": "AND",
        "rules": [
            {"field": "debt_to_equity", "op": "<=", "value": 0.5},
        ],
    },
    "high_roe": {
        "name": "High-ROE Companies",
        "description": "Capital-efficient businesses with ROE >= 20%.",
        "logic": "AND",
        "rules": [
            {"field": "roe", "op": ">=", "value": 20.0},
        ],
    },
    "technical_breakout": {
        "name": "Technical Breakout Candidates",
        "description": "Price above SMA50, bullish SMA20 > SMA50 crossover, and positive MACD.",
        "logic": "AND",
        "rules": [
            {"field": "price_vs_sma50_pct", "op": ">", "value": 0.0},
            {"field": "sma_crossover", "op": "==", "value": "BULLISH"},
            {"field": "macd_signal_state", "op": "==", "value": "BULLISH"},
        ],
    },
}

def _safe_num(val, scale=1.0, decimals=2):
    if val is None:
        return None
    try:
        f = float(val)
        if not math.isfinite(f):
            return None
        return round(f * scale, decimals)
    except Exception:
        return None

def fetch_stock_screener_record(symbol, name=None, sector="Unclassified", force_refresh=False, db_path=None):
    """
    Fetch fundamental and technical metrics for a single NSE/BSE stock from yfinance.
    Never invents missing values: missing metrics remain None (displayed as Unavailable).
    """
    sym = symbol.strip().upper()
    exchange = "BSE" if sym.endswith(".BO") else "NSE"
    cache_key = f"screener:{sym}"
    cached, is_stale = _read_cache(cache_key, 3600, db_path=db_path)
    if cached and not is_stale and not force_refresh:
        return cached

    if yf is None or pd is None:
        return cached

    try:
        t = yf.Ticker(sym)
        info = t.info or {}
        hist = t.history(period="1y", interval="1d")

        # Fundamentals (all explicitly None if unavailable)
        mcap_raw = info.get("marketCap")
        market_cap_cr = _safe_num(mcap_raw, scale=1e-7, decimals=1) if mcap_raw else None
        pe = _safe_num(info.get("trailingPE"))
        pb = _safe_num(info.get("priceToBook"))
        peg = _safe_num(info.get("pegRatio"))
        roe = _safe_num(info.get("returnOnEquity"), scale=100.0)
        roa = _safe_num(info.get("returnOnAssets"), scale=100.0)
        # yfinance does not directly provide Indian ROCE or Interest Coverage reliably
        roce = None
        interest_coverage = None
        dte_raw = info.get("debtToEquity")
        debt_to_equity = _safe_num(dte_raw, scale=0.01) if dte_raw is not None else None
        operating_margin = _safe_num(info.get("operatingMargins"), scale=100.0)
        sales_growth = _safe_num(info.get("revenueGrowth"), scale=100.0)
        profit_growth = _safe_num(info.get("earningsGrowth"), scale=100.0)
        eps_growth = _safe_num(info.get("earningsQuarterlyGrowth"), scale=100.0)

        # Technicals from 1Y daily OHLCV
        price = None
        rsi_14 = None
        sma_20 = None
        sma_50 = None
        ema_20 = None
        ema_50 = None
        sma_crossover = None
        ema_crossover = None
        macd_signal_state = None
        price_vs_sma50_pct = None
        volume_change_pct = None
        ret_1m = ret_3m = ret_6m = ret_1y = None

        if hist is not None and not hist.empty and len(hist) >= 20:
            closes = hist["Close"].dropna()
            vols = hist["Volume"].dropna()
            if len(closes) >= 20:
                price = round(float(closes.iloc[-1]), 2)
                sma_20 = round(float(closes.rolling(20).mean().iloc[-1]), 2)
                ema_20 = round(float(closes.ewm(span=20, adjust=False).mean().iloc[-1]), 2)

                # RSI 14
                delta = closes.diff()
                gain = delta.clip(lower=0).rolling(14).mean()
                loss = (-delta.clip(upper=0)).rolling(14).mean()
                rs = gain / loss.replace(0, np.nan)
                rsi_series = 100 - (100 / (1 + rs))
                if not pd.isna(rsi_series.iloc[-1]):
                    rsi_14 = round(float(rsi_series.iloc[-1]), 2)

                # MACD (12, 26, 9)
                ema12 = closes.ewm(span=12, adjust=False).mean()
                ema26 = closes.ewm(span=26, adjust=False).mean()
                macd = ema12 - ema26
                sig = macd.ewm(span=9, adjust=False).mean()
                macd_signal_state = "BULLISH" if float(macd.iloc[-1]) > float(sig.iloc[-1]) else "BEARISH"

                if len(closes) >= 50:
                    sma_50 = round(float(closes.rolling(50).mean().iloc[-1]), 2)
                    ema_50 = round(float(closes.ewm(span=50, adjust=False).mean().iloc[-1]), 2)
                    sma_crossover = "BULLISH" if sma_20 > sma_50 else "BEARISH"
                    ema_crossover = "BULLISH" if ema_20 > ema_50 else "BEARISH"
                    if sma_50 > 0:
                        price_vs_sma50_pct = round(((price - sma_50) / sma_50) * 100.0, 2)

                # Volume change vs 20-day avg
                if len(vols) >= 20:
                    avg_v = float(vols.iloc[-20:].mean())
                    if avg_v > 0:
                        volume_change_pct = round(((float(vols.iloc[-1]) - avg_v) / avg_v) * 100.0, 2)

                # Trailing returns
                def _ret(obs):
                    if len(closes) > obs and float(closes.iloc[-obs - 1]) > 0:
                        return round(((price - float(closes.iloc[-obs - 1])) / float(closes.iloc[-obs - 1])) * 100.0, 2)
                    return None

                ret_1m = _ret(21)
                ret_3m = _ret(63)
                ret_6m = _ret(126)
                ret_1y = _ret(min(len(closes) - 1, 250)) if len(closes) >= 200 else None

        now_iso = utc_now_iso()
        record = {
            "symbol": sym,
            "name": name or info.get("shortName") or sym,
            "exchange": exchange,
            "sector": info.get("sector") or sector,
            "price": price,
            # Fundamentals
            "market_cap_cr": market_cap_cr,
            "pe": pe,
            "pb": pb,
            "peg": peg,
            "roe": roe,
            "roce": roce,
            "roa": roa,
            "debt_to_equity": debt_to_equity,
            "interest_coverage": interest_coverage,
            "operating_margin": operating_margin,
            "sales_growth": sales_growth,
            "profit_growth": profit_growth,
            "eps_growth": eps_growth,
            # Technicals
            "rsi_14": rsi_14,
            "sma_20": sma_20,
            "sma_50": sma_50,
            "sma_crossover": sma_crossover,
            "ema_crossover": ema_crossover,
            "macd_signal_state": macd_signal_state,
            "price_vs_sma50_pct": price_vs_sma50_pct,
            "volume_change_pct": volume_change_pct,
            "return_1m": ret_1m,
            "return_3m": ret_3m,
            "return_6m": ret_6m,
            "return_1y": ret_1y,
            # Metadata
            "data_source": "yfinance (delayed/indicative)",
            "reporting_period": "TTM / Latest Filing",
            "last_updated": now_iso,
        }
        _write_cache(cache_key, "SCREENER", sym, record, record["data_source"], now_iso, db_path=db_path)
        return record
    except Exception:
        return cached

def _eval_rule(record, rule):
    field = rule.get("field")
    op = rule.get("op", ">=")
    target = rule.get("value")
    val = record.get(field)
    if val is None:
        return False  # Missing data never passes a numeric/string filter

    if isinstance(val, str) or isinstance(target, str) and op in ("==", "!="):
        v_str = str(val).upper()
        t_str = str(target).upper()
        return v_str == t_str if op == "==" else v_str != t_str

    try:
        v_num = float(val)
        t_num = float(target)
    except Exception:
        return False

    if op == ">": return v_num > t_num
    if op == ">=": return v_num >= t_num
    if op == "<": return v_num < t_num
    if op == "<=": return v_num <= t_num
    if op == "==": return abs(v_num - t_num) < 1e-6
    if op == "!=": return abs(v_num - t_num) >= 1e-6
    return False

def filter_and_sort_records(records, rules=None, logic="AND", search="", sort_by="market_cap_cr", sort_dir="desc", page=1, page_size=10):
    """Apply AND/OR rules, text search, sorting, and pagination to screener records."""
    rules = rules or []
    logic = (logic or "AND").upper()
    q = (search or "").strip().lower()

    filtered = []
    for rec in records:
        if not rec:
            continue
        if q and q not in rec.get("symbol", "").lower() and q not in rec.get("name", "").lower() and q not in rec.get("sector", "").lower():
            continue
        if rules:
            results = [_eval_rule(rec, r) for r in rules]
            passed = all(results) if logic == "AND" else any(results)
            if not passed:
                continue
        filtered.append(rec)

    reverse = (sort_dir or "desc").lower() == "desc"
    def _sort_key(item):
        v = item.get(sort_by)
        if v is None:
            return (1, 0)  # Always push Unavailable (None) to the bottom
        if isinstance(v, (int, float)):
            return (0, -v if reverse else v)
        return (0, str(v).lower())

    filtered.sort(key=_sort_key, reverse=(False if isinstance(filtered[0].get(sort_by) if filtered else 0, (int, float)) else reverse))

    total = len(filtered)
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 10)))
    start = (page - 1) * page_size
    end = start + page_size

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, math.ceil(total / page_size)),
        "items": filtered[start:end],
    }

def run_screener(rules=None, logic="AND", search="", sort_by="market_cap_cr", sort_dir="desc", page=1, page_size=10, symbols=None, force_refresh=False, db_path=None):
    universe = DEFAULT_UNIVERSE
    if symbols:
        universe = [{"symbol": s.strip().upper(), "name": s.strip().upper(), "sector": "Unclassified"} for s in symbols if s.strip()]

    records = []
    for item in universe:
        rec = fetch_stock_screener_record(item["symbol"], name=item.get("name"), sector=item.get("sector", "Unclassified"), force_refresh=force_refresh, db_path=db_path)
        if rec:
            records.append(rec)

    res = filter_and_sort_records(records, rules=rules, logic=logic, search=search, sort_by=sort_by, sort_dir=sort_dir, page=page, page_size=page_size)
    res["ok"] = True
    res["universe_size"] = len(universe)
    res["data_note"] = "Fundamental & technical metrics from yfinance (delayed/indicative). Unavailable fields are shown as 'N/A', never zero."
    return res

def save_custom_screen(name, logic, rules, user_id=1, db_path=None):
    name = (name or "").strip()
    if not name:
        return False, "Screen name is required."
    payload = json.dumps({"logic": logic.upper(), "rules": rules})
    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO saved_screens (user_id, name, criteria_json, created_at) VALUES (?, ?, ?, ?)",
            (user_id, name, payload, utc_now_iso()),
        )
    return True, f"Saved screen '{name}'."

def list_saved_screens(user_id=1, db_path=None):
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM saved_screens WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()
        out = []
        for r in rows:
            crit = json.loads(r["criteria_json"])
            out.append({"id": r["id"], "name": r["name"], "logic": crit.get("logic", "AND"), "rules": crit.get("rules", []), "created_at": r["created_at"]})
        return out
    finally:
        conn.close()

def delete_saved_screen(screen_id, user_id=1, db_path=None):
    with db_transaction(db_path) as conn:
        conn.execute("DELETE FROM saved_screens WHERE id=? AND user_id=?", (screen_id, user_id))
    return True, "Saved screen deleted."


def get_stock_peer_comparison(symbol, db_path=None):
    """
    Screener.in / Tickertape-style Peer Comparison & Ranking:
    Finds peers in the same sector as `symbol` and ranks them by a composite fundamental + technical score.
    """
    sym = symbol.strip().upper()
    if not (sym.endswith(".NS") or sym.endswith(".BO")):
        sym += ".NS"

    target = fetch_stock_screener_record(sym, db_path=db_path)
    target_sector = (target.get("sector") if target else None) or "Unclassified"

    # Match peers in same sector from DEFAULT_UNIVERSE
    peer_items = [u for u in DEFAULT_UNIVERSE if u["symbol"] != sym and (u["sector"].lower() == target_sector.lower() or target_sector.lower() in u["sector"].lower())]
    if len(peer_items) < 3:
        # Fallback: pick top 4 liquid NSE peers for comparison
        peer_items = [u for u in DEFAULT_UNIVERSE if u["symbol"] != sym][:4]

    records = [target] if target else []
    for p in peer_items[:5]:
        rec = fetch_stock_screener_record(p["symbol"], name=p["name"], sector=p["sector"], db_path=db_path)
        if rec:
            records.append(rec)

    for rec in records:
        score = 50.0
        if rec.get("roe") is not None: score += min(20.0, rec["roe"] * 0.5)
        if rec.get("operating_margin") is not None: score += min(10.0, rec["operating_margin"] * 0.3)
        if rec.get("return_6m") is not None: score += min(15.0, max(-10.0, rec["return_6m"] * 0.5))
        if rec.get("sma_crossover") == "BULLISH": score += 5.0
        if rec.get("macd_signal_state") == "BULLISH": score += 5.0
        rec["composite_score"] = round(max(10.0, min(99.0, score)), 1)
        rec["is_target"] = (rec["symbol"] == sym)

    records.sort(key=lambda x: x.get("composite_score", 0), reverse=True)
    for idx, rec in enumerate(records, 1):
        rec["rank"] = idx

    return {
        "ok": bool(records),
        "symbol": sym,
        "sector": target_sector,
        "peers": records,
        "note": "Composite rank combines ROE, Operating Margin, 6M Momentum, SMA20/50 & MACD signals.",
    }

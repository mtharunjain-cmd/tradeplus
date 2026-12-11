import json
import time
import datetime
import requests
from config import Config
from database.connection import get_connection, utc_now_iso

try:
    import yfinance as yf
except ImportError:
    yf = None

try:
    import pandas as pd
    import numpy as np
except ImportError:
    pd = None
    np = None

PROVIDER_STATUS = {
    "yfinance": {"ok": True, "last_error": None, "last_checked": None},
    "mfapi": {"ok": True, "last_error": None, "last_checked": None},
}

def _parse_iso(ts_str):
    try:
        return datetime.datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except Exception:
        return None

def _read_cache(cache_key, ttl_seconds, db_path=None):
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM market_data_cache WHERE cache_key=?", (cache_key,)).fetchone()
        if not row:
            return None, True
        retrieved = _parse_iso(row["retrieved_at"])
        now = datetime.datetime.now(datetime.timezone.utc)
        age = (now - retrieved).total_seconds() if retrieved else ttl_seconds + 1
        is_stale = age > ttl_seconds
        payload = json.loads(row["payload"])
        payload["source"] = row["source"]
        payload["data_timestamp"] = row["data_timestamp"]
        payload["retrieved_at"] = row["retrieved_at"]
        payload["is_stale"] = is_stale
        payload["freshness"] = "STALE_CACHE" if is_stale else "FRESH_CACHE"
        return payload, is_stale
    finally:
        conn.close()

def _write_cache(cache_key, data_type, symbol, payload, source, data_timestamp, db_path=None):
    conn = get_connection(db_path)
    try:
        conn.execute(
            """INSERT OR REPLACE INTO market_data_cache
               (cache_key, data_type, symbol, payload, source, data_timestamp, retrieved_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (cache_key, data_type, symbol, json.dumps(payload), source, data_timestamp, utc_now_iso()),
        )
    finally:
        conn.close()

def get_quote(symbol, force_refresh=False, db_path=None):
    """Fetch delayed/indicative equity quote with SQLite caching and stale fallback."""
    sym = symbol.strip().upper()
    cache_key = f"quote:{sym}"
    cached, is_stale = _read_cache(cache_key, Config.PRICE_CACHE_TTL_SECONDS, db_path=db_path)
    if cached and not is_stale and not force_refresh:
        return cached

    last_err = None
    if yf is not None:
        for attempt in range(Config.MAX_RETRIES + 1):
            try:
                t = yf.Ticker(sym)
                hist = t.history(period="5d")
                if hist is not None and not hist.empty:
                    curr = float(hist["Close"].iloc[-1])
                    prev = float(hist["Close"].iloc[-2]) if len(hist) > 1 else curr
                    chg_pct = ((curr - prev) / prev * 100) if prev else 0.0
                    try:
                        info = t.fast_info
                        if hasattr(info, "last_price") and info.last_price:
                            curr = float(info.last_price)
                    except Exception:
                        pass
                    data_ts = str(hist.index[-1])
                    payload = {
                        "symbol": sym,
                        "name": sym,
                        "price": round(curr, 2),
                        "prev_close": round(prev, 2),
                        "change_pct": round(chg_pct, 2),
                        "currency": "INR",
                        "frequency": "delayed_indicative",
                        "source": "yfinance (delayed/indicative)",
                        "data_timestamp": data_ts,
                        "retrieved_at": utc_now_iso(),
                        "is_stale": False,
                        "freshness": "LIVE_FETCH",
                    }
                    _write_cache(cache_key, "QUOTE", sym, payload, payload["source"], data_ts, db_path=db_path)
                    PROVIDER_STATUS["yfinance"] = {"ok": True, "last_error": None, "last_checked": utc_now_iso()}
                    return payload
            except Exception as e:
                last_err = str(e)
                time.sleep(0.2)

    PROVIDER_STATUS["yfinance"] = {"ok": False, "last_error": last_err or "Provider unavailable", "last_checked": utc_now_iso()}
    if cached:
        cached["is_stale"] = True
        cached["freshness"] = "STALE_FALLBACK"
        cached["warning"] = "Live fetch failed; displaying last cached price."
        return cached
    return None

def get_mf_nav(scheme_code, force_refresh=False, db_path=None):
    code = str(scheme_code).strip()
    cache_key = f"mf_nav:{code}"
    cached, is_stale = _read_cache(cache_key, Config.MF_NAV_CACHE_TTL_SECONDS, db_path=db_path)
    if cached and not is_stale and not force_refresh:
        return cached

    last_err = None
    for _ in range(Config.MAX_RETRIES + 1):
        try:
            r = requests.get(f"https://api.mfapi.in/mf/{code}", timeout=Config.HTTP_TIMEOUT_SECONDS)
            r.raise_for_status()
            data = r.json()
            latest = data["data"][0]
            payload = {
                "scheme_code": code,
                "scheme_name": data["meta"]["scheme_name"],
                "nav": float(latest["nav"]),
                "date": latest["date"],
                "currency": "INR",
                "frequency": "daily_eod",
                "source": "MFapi.in (AMFI NAV)",
                "data_timestamp": latest["date"],
                "retrieved_at": utc_now_iso(),
                "is_stale": False,
                "freshness": "LIVE_FETCH",
            }
            _write_cache(cache_key, "MF_NAV", code, payload, payload["source"], latest["date"], db_path=db_path)
            PROVIDER_STATUS["mfapi"] = {"ok": True, "last_error": None, "last_checked": utc_now_iso()}
            return payload
        except Exception as e:
            last_err = str(e)
            time.sleep(0.2)

    PROVIDER_STATUS["mfapi"] = {"ok": False, "last_error": last_err or "Provider unavailable", "last_checked": utc_now_iso()}
    if cached:
        cached["is_stale"] = True
        cached["freshness"] = "STALE_FALLBACK"
        cached["warning"] = "MFapi.in fetch failed; displaying last cached NAV."
        return cached
    return None

def get_chart_ohlc(symbol, tf="6M", db_path=None):
    sym = symbol.strip().upper()
    tf_map = {
        "1D": ("1d", "5m"),
        "5D": ("5d", "15m"),
        "1M": ("1mo", "1d"),
        "6M": ("6mo", "1d"),
        "1Y": ("1y", "1d"),
        "MAX": ("5y", "1wk"),
    }
    period, interval = tf_map.get(tf, ("6mo", "1d"))
    cache_key = f"ohlc:{sym}:{tf}"
    cached, is_stale = _read_cache(cache_key, Config.OHLC_CACHE_TTL_SECONDS, db_path=db_path)
    if cached and not is_stale:
        return cached

    if yf is None or pd is None or np is None:
        return cached

    try:
        t = yf.Ticker(sym)
        df = t.history(period=period, interval=interval)
        if df is None or df.empty:
            return cached

        df = df.dropna(subset=["Open", "High", "Low", "Close"]).copy()
        df["SMA20"] = df["Close"].rolling(window=20).mean()
        df["EMA50"] = df["Close"].ewm(span=50, adjust=False).mean()
        delta = df["Close"].diff()
        gain = delta.clip(lower=0).rolling(window=14).mean()
        loss = (-delta.clip(upper=0)).rolling(window=14).mean()
        rs = gain / loss.replace(0, np.nan)
        df["RSI14"] = 100 - (100 / (1 + rs))

        candles, volumes, sma20, ema50, rsi14 = [], [], [], [], []
        seen_times = set()
        ist_offset = 19800

        for idx, row in df.iterrows():
            ts = int(idx.timestamp()) + ist_offset
            if ts in seen_times:
                continue
            seen_times.add(ts)
            o, h, l, c = round(float(row["Open"]), 2), round(float(row["High"]), 2), round(float(row["Low"]), 2), round(float(row["Close"]), 2)
            v = int(row["Volume"]) if not pd.isna(row["Volume"]) else 0
            candles.append({"time": ts, "open": o, "high": h, "low": l, "close": c})
            volumes.append({"time": ts, "value": v, "color": "rgba(34,197,94,0.35)" if c >= o else "rgba(239,68,68,0.35)"})
            if not pd.isna(row["SMA20"]):
                sma20.append({"time": ts, "value": round(float(row["SMA20"]), 2)})
            if not pd.isna(row["EMA50"]):
                ema50.append({"time": ts, "value": round(float(row["EMA50"]), 2)})
            if not pd.isna(row["RSI14"]):
                rsi14.append({"time": ts, "value": round(float(row["RSI14"]), 2)})

        curr_price = candles[-1]["close"]
        prev_close = candles[-2]["close"] if len(candles) > 1 else curr_price
        chg = round(curr_price - prev_close, 2)
        chg_pct = round((chg / prev_close) * 100, 2) if prev_close else 0.0

        payload = {
            "symbol": sym,
            "price": curr_price,
            "change": chg,
            "change_pct": chg_pct,
            "candles": candles,
            "volumes": volumes,
            "sma20": sma20,
            "ema50": ema50,
            "rsi14": rsi14,
            "source": "yfinance (delayed/indicative)",
            "data_timestamp": str(df.index[-1]),
            "retrieved_at": utc_now_iso(),
            "is_stale": False,
            "freshness": "LIVE_FETCH",
        }
        _write_cache(cache_key, "OHLC", sym, payload, payload["source"], payload["data_timestamp"], db_path=db_path)
        return payload
    except Exception:
        if cached:
            cached["is_stale"] = True
            cached["freshness"] = "STALE_FALLBACK"
            return cached
        return None

def get_provider_health():
    return PROVIDER_STATUS

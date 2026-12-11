import requests

# Built-in Indian NSE/BSE equity & ETF directory for instant offline/fallback matching
INDIAN_STOCK_DIRECTORY = [
    {"base": "RELIANCE", "name": "Reliance Industries Limited", "type": "EQUITY"},
    {"base": "TCS", "name": "Tata Consultancy Services Limited", "type": "EQUITY"},
    {"base": "HDFCBANK", "name": "HDFC Bank Limited", "type": "EQUITY"},
    {"base": "INFY", "name": "Infosys Limited", "type": "EQUITY"},
    {"base": "ICICIBANK", "name": "ICICI Bank Limited", "type": "EQUITY"},
    {"base": "SBIN", "name": "State Bank of India", "type": "EQUITY"},
    {"base": "ITC", "name": "ITC Limited", "type": "EQUITY"},
    {"base": "BHARTIARTL", "name": "Bharti Airtel Limited", "type": "EQUITY"},
    {"base": "HINDUNILVR", "name": "Hindustan Unilever Limited", "type": "EQUITY"},
    {"base": "LT", "name": "Larsen & Toubro Limited", "type": "EQUITY"},
    {"base": "BAJFINANCE", "name": "Bajaj Finance Limited", "type": "EQUITY"},
    {"base": "TATAMOTORS", "name": "Tata Motors Limited", "type": "EQUITY"},
    {"base": "MARUTI", "name": "Maruti Suzuki India Limited", "type": "EQUITY"},
    {"base": "SUNPHARMA", "name": "Sun Pharmaceutical Industries Limited", "type": "EQUITY"},
    {"base": "WIPRO", "name": "Wipro Limited", "type": "EQUITY"},
    {"base": "HCLTECH", "name": "HCL Technologies Limited", "type": "EQUITY"},
    {"base": "KOTAKBANK", "name": "Kotak Mahindra Bank Limited", "type": "EQUITY"},
    {"base": "AXISBANK", "name": "Axis Bank Limited", "type": "EQUITY"},
    {"base": "M&M", "name": "Mahindra & Mahindra Limited", "type": "EQUITY"},
    {"base": "ZOMATO", "name": "Eternal Limited (Zomato)", "type": "EQUITY"},
    {"base": "TATASTEEL", "name": "Tata Steel Limited", "type": "EQUITY"},
    {"base": "NTPC", "name": "NTPC Limited", "type": "EQUITY"},
    {"base": "POWERGRID", "name": "Power Grid Corporation of India", "type": "EQUITY"},
    {"base": "ONGC", "name": "Oil & Natural Gas Corporation", "type": "EQUITY"},
    {"base": "TITAN", "name": "Titan Company Limited", "type": "EQUITY"},
    {"base": "ASIANPAINT", "name": "Asian Paints Limited", "type": "EQUITY"},
    {"base": "ULTRACEMCO", "name": "UltraTech Cement Limited", "type": "EQUITY"},
    {"base": "ADANIENT", "name": "Adani Enterprises Limited", "type": "EQUITY"},
    {"base": "ADANIPORTS", "name": "Adani Ports and Special Economic Zone", "type": "EQUITY"},
    {"base": "BAJAJFINSV", "name": "Bajaj Finserv Limited", "type": "EQUITY"},
    {"base": "NESTLEIND", "name": "Nestle India Limited", "type": "EQUITY"},
    {"base": "COALINDIA", "name": "Coal India Limited", "type": "EQUITY"},
    {"base": "JSWSTEEL", "name": "JSW Steel Limited", "type": "EQUITY"},
    {"base": "DRREDDY", "name": "Dr. Reddy's Laboratories Limited", "type": "EQUITY"},
    {"base": "CIPLA", "name": "Cipla Limited", "type": "EQUITY"},
    {"base": "TECHM", "name": "Tech Mahindra Limited", "type": "EQUITY"},
    {"base": "INDUSINDBK", "name": "IndusInd Bank Limited", "type": "EQUITY"},
    {"base": "TRENT", "name": "Trent Limited", "type": "EQUITY"},
    {"base": "HAL", "name": "Hindustan Aeronautics Limited", "type": "EQUITY"},
    {"base": "BEL", "name": "Bharat Electronics Limited", "type": "EQUITY"},
    {"base": "IRCTC", "name": "Indian Railway Catering & Tourism Corp", "type": "EQUITY"},
    {"base": "JIOFIN", "name": "Jio Financial Services Limited", "type": "EQUITY"},
    {"base": "NIFTYBEES", "name": "Nippon India ETF Nifty 50 BeES", "type": "ETF"},
    {"base": "BANKBEES", "name": "Nippon India ETF Bank BeES", "type": "ETF"},
    {"base": "JUNIORBEES", "name": "Nippon India ETF Junior BeES", "type": "ETF"},
    {"base": "TATAGOLD", "name": "Tata Gold Exchange Traded Fund", "type": "ETF"},
    {"base": "TATSILV", "name": "Tata Silver Exchange Traded Fund", "type": "ETF"},
    {"base": "GOLDBEES", "name": "Nippon India ETF Gold BeES", "type": "ETF"},
    {"base": "LIQUIDBEES", "name": "Nippon India ETF Liquid BeES", "type": "ETF"},
    {"base": "MON100", "name": "Motilal Oswal Nasdaq 100 ETF", "type": "ETF"},
]

def search_indian_stocks(query, include_prices=False, limit=12, db_path=None):
    """
    FinPulse-style instant NSE/BSE stock & ETF search.
    Returns individual rows for NSE (.NS) and BSE (.BO) with company name, asset_type, exchange, and symbol.
    """
    q = (query or "").strip()
    q_low = q.lower().replace(".ns", "").replace(".bo", "")
    results = []
    seen_syms = set()

    # 1. Query Yahoo Finance live search first for complete Indian NSE/BSE coverage (e.g. JPL, Zomato, etc.)
    if len(q_low) >= 2:
        try:
            r = requests.get(
                "https://query1.finance.yahoo.com/v1/finance/search",
                params={"q": q, "quotesCount": 16, "newsCount": 0},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=3,
            )
            if r.status_code == 200:
                for item in r.json().get("quotes", []):
                    sym = str(item.get("symbol", "")).upper()
                    if not (sym.endswith(".NS") or sym.endswith(".BO")):
                        continue
                    if sym in seen_syms:
                        continue
                    seen_syms.add(sym)
                    exch = "NSE" if sym.endswith(".NS") else "BSE"
                    qtype = str(item.get("quoteType") or "EQUITY").upper()
                    name = item.get("longname") or item.get("shortname") or sym.rsplit(".", 1)[0]
                    results.append({
                        "symbol": sym,
                        "base": sym.rsplit(".", 1)[0],
                        "name": name,
                        "asset_type": qtype,
                        "exchange": exch,
                        "nse_symbol": f"{sym.rsplit('.', 1)[0]}.NS",
                        "bse_symbol": f"{sym.rsplit('.', 1)[0]}.BO",
                    })
                    if len(results) >= limit:
                        break
        except Exception:
            pass

    # 2. Supplement / fallback from local Indian directory (produces both NSE & BSE rows)
    if len(results) < limit:
        for s in INDIAN_STOCK_DIRECTORY:
            if not q_low or q_low in s["base"].lower() or q_low in s["name"].lower():
                for suffix, exch in ((".NS", "NSE"), (".BO", "BSE")):
                    sym = f"{s['base']}{suffix}"
                    if sym not in seen_syms:
                        seen_syms.add(sym)
                        results.append({
                            "symbol": sym,
                            "base": s["base"],
                            "name": s["name"],
                            "asset_type": s["type"],
                            "exchange": exch,
                            "nse_symbol": f"{s['base']}.NS",
                            "bse_symbol": f"{s['base']}.BO",
                        })
                        if len(results) >= limit:
                            break
            if len(results) >= limit:
                break

    return results[:limit]

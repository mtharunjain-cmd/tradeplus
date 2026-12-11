import urllib.parse
import xml.etree.ElementTree as ET
import requests
from config import Config
from database.connection import utc_now_iso

try:
    import yfinance as yf
except ImportError:
    yf = None

def get_stock_news_and_events(symbol, company_name=None):
    """
    Aggregate stock news from Google News RSS (covering ET, Moneycontrol, Mint, Business Standard, etc.)
    and Yahoo Finance News, plus upcoming corporate events (earnings, ex-dividend dates) from yfinance.
    """
    sym = (symbol or "RELIANCE.NS").strip().upper()
    clean_name = (company_name or sym.replace(".NS", "").replace(".BO", "")).strip()
    news_items = []
    seen_titles = set()

    # 1. Google News RSS (India edition)
    try:
        q = urllib.parse.quote(f"{clean_name} stock share India")
        rss_url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
        r = requests.get(rss_url, timeout=Config.HTTP_TIMEOUT_SECONDS, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200:
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[:18]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                src_el = item.find("source")
                source = src_el.text.strip() if (src_el is not None and src_el.text) else "Google News"
                key = title.lower()[:60]
                if title and key not in seen_titles:
                    seen_titles.add(key)
                    news_items.append({
                        "title": title,
                        "link": link,
                        "source": source,
                        "published": pub,
                        "provider": "Google News RSS",
                    })
    except Exception:
        pass

    # 2. Yahoo Finance News + Upcoming Corporate Events
    events = []
    if yf is not None:
        try:
            t = yf.Ticker(sym)
            # Yahoo News
            for n in (t.news or [])[:10]:
                content = n.get("content", {}) if isinstance(n.get("content"), dict) else {}
                title = n.get("title") or content.get("title") or ""
                link = n.get("link") or (content.get("canonicalUrl", {}) or {}).get("url") or ""
                publisher = n.get("publisher") or (content.get("provider", {}) or {}).get("displayName") or "Yahoo Finance"
                pub_ts = n.get("providerPublishTime") or content.get("pubDate") or ""
                key = title.lower()[:60]
                if title and key not in seen_titles:
                    seen_titles.add(key)
                    news_items.append({
                        "title": title,
                        "link": link,
                        "source": publisher,
                        "published": str(pub_ts),
                        "provider": "Yahoo Finance",
                    })

            # Upcoming Calendar Events (Earnings, Ex-Dividend, Dividend Date)
            cal = getattr(t, "calendar", None)
            if isinstance(cal, dict):
                if cal.get("Earnings Date"):
                    ed = cal["Earnings Date"]
                    ed_str = ", ".join(str(x) for x in ed) if isinstance(ed, list) else str(ed)
                    events.append({"event": "Upcoming Earnings / Results", "date": ed_str, "details": f"Est. EPS: {cal.get('Earnings Average', 'N/A')}"})
                if cal.get("Ex-Dividend Date"):
                    events.append({"event": "Ex-Dividend Date", "date": str(cal["Ex-Dividend Date"]), "details": "Eligible shareholders receive declared dividend."})
                if cal.get("Dividend Date"):
                    events.append({"event": "Dividend Payout Date", "date": str(cal["Dividend Date"]), "details": "Scheduled dividend credit date."})
        except Exception:
            pass

    if not events:
        events.append({
            "event": "No Scheduled Exchange Corporate Actions Found",
            "date": "Check NSE/BSE",
            "details": f"No upcoming earnings or ex-dividend dates currently reported by yfinance for {sym}.",
        })

    return {
        "ok": True,
        "symbol": sym,
        "company_name": clean_name,
        "news_count": len(news_items),
        "news": news_items,
        "events": events,
        "retrieved_at": utc_now_iso(),
    }

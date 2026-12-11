from database.connection import get_connection
from services.tax_engine import estimate_indian_taxes

def answer_chatbot_query(message, user_id=1, db_path=None):
    """
    100% Free, fast, local portfolio-aware TradeSim Assistant.
    Reads live SQLite balances, holdings, orders, and tax estimates without any external API key.
    """
    q = (message or "").strip().lower()
    if not q:
        return "Ask me about your virtual cash, holdings, P&L, Groww charges, Indian capital gains tax, or how to use any TradeSim tool!"

    conn = get_connection(db_path)
    try:
        acc = conn.execute("SELECT cash, initial_capital FROM account WHERE user_id=?", (user_id,)).fetchone()
        holdings = conn.execute("SELECT symbol, qty, avg_price FROM holdings WHERE user_id=?", (user_id,)).fetchall()
        mfs = conn.execute("SELECT scheme_name, units, avg_nav FROM mf_holdings WHERE user_id=?", (user_id,)).fetchall()
        orders_cnt = conn.execute("SELECT COUNT(*) FROM orders WHERE user_id=?", (user_id,)).fetchone()[0]
        total_chg = conn.execute("SELECT COALESCE(SUM(charges), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (user_id,)).fetchone()[0]
        realized = conn.execute("SELECT COALESCE(SUM(realized_pnl), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (user_id,)).fetchone()[0]
    finally:
        conn.close()

    cash = round(float(acc["cash"]), 2) if acc else 0.0

    if any(w in q for w in ("cash", "balance", "money", "fund")):
        return f"Your available virtual cash is ₹{cash:,.2f}. You can add or reset funds anytime using the top-right '+ Add Cash' button."

    if any(w in q for w in ("holding", "portfolio", "stock", "share", "mf", "mutual")):
        eq_str = ", ".join([f"{h['symbol']} ({h['qty']} @ ₹{h['avg_price']:.1f})" for h in holdings[:5]]) or "None"
        mf_str = ", ".join([f"{m['scheme_name'][:25]} ({m['units']:.2f} units)" for m in mfs[:3]]) or "None"
        return f"Stocks/ETFs ({len(holdings)}): {eq_str}. Mutual Funds ({len(mfs)}): {mf_str}. Click any holding in Portfolio & Positions to view its Zerodha-style purchase chart!"

    if any(w in q for w in ("pnl", "profit", "loss", "return")):
        return f"Your Realized P&L (net of Groww charges) is ₹{realized:,.2f} across {orders_cnt} total orders. Click the Overall P&L card on the Dashboard for a full breakdown."

    if any(w in q for w in ("tax", "stcg", "ltcg", "itr", "govt", "pay")):
        rep = estimate_indian_taxes(fy="2026-27", user_id=user_id, db_path=db_path)
        s = rep["summary"]
        return f"For FY 2026-27: STCG is ₹{s['stcg_gain']:,.2f} (est. tax ₹{s['est_stcg_tax']:,.2f} @ 20%), LTCG is ₹{s['ltcg_gain']:,.2f} (est. tax ₹{s['est_ltcg_tax']:,.2f} @ 12.5% above ₹1.25L exemption). Visit Tax Centre to export PDF/Excel/CSV or open incometax.gov.in."

    if any(w in q for w in ("charge", "brokerage", "groww", "stt", "dp")):
        return f"You have paid ₹{total_chg:,.2f} in simulated Groww charges so far. Groww charges min(₹20, 0.1%) brokerage (floor ₹5), 0.1% STT on CNC, ₹20 DP charge on CNC sells, and 18% GST."

    if any(w in q for w in ("export", "pdf", "excel", "csv", "report")):
        return "Open the 'Reports & Export Hub' tab to download your Full Portfolio, Stocks, Mutual Funds, Buy-only/Sell-only Orders, Cash Ledger, or Tax Statement in Excel (.xlsx), PDF, or CSV."

    if any(w in q for w in ("news", "event", "dividend", "earning")):
        return "Open the 'News & Events' tab and type any stock name to see live aggregated news headlines (ET, Moneycontrol, Mint, Yahoo) plus upcoming earnings and ex-dividend dates."

    return f"I'm your free local TradeSim Assistant! Right now you have ₹{cash:,.2f} cash, {len(holdings)} stock/ETF holdings, and {len(mfs)} mutual funds. Try asking about your 'balance', 'holdings', 'P&L', 'tax', 'charges', 'news', or 'export'."

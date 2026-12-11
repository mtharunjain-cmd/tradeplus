import json
import datetime
from collections import deque
from database.connection import get_connection, db_transaction, utc_now_iso
from services.performance import parse_iso_date
from services.portfolio_engine import is_etf_symbol

def get_fy_bounds(fy_str):
    """Convert Indian Financial Year string like '2026-27' into (2026-04-01, 2027-03-31)."""
    try:
        start_yr = int(fy_str.split("-")[0])
        return datetime.date(start_yr, 4, 1), datetime.date(start_yr + 1, 3, 31)
    except Exception:
        today = datetime.date.today()
        yr = today.year if today.month >= 4 else today.year - 1
        return datetime.date(yr, 4, 1), datetime.date(yr + 1, 3, 31)

def list_tax_rules(db_path=None):
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM tax_rules ORDER BY asset_category, gain_type, effective_from DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

def _find_applicable_rule(rules, asset_category, holding_days, sale_date_iso):
    """Select the effective-date tax rule matching asset category, holding period, and sale date."""
    candidates = []
    for r in rules:
        if r["asset_category"] != asset_category:
            continue
        if r["effective_from"] > sale_date_iso:
            continue
        if r["effective_to"] and sale_date_iso > r["effective_to"]:
            continue
        min_d = r["min_holding_days"]
        max_d = r["max_holding_days"]
        if holding_days >= min_d and (max_d is None or holding_days <= max_d):
            candidates.append(r)
    if not candidates:
        return None
    candidates.sort(key=lambda x: x["effective_from"], reverse=True)
    return candidates[0]

def estimate_indian_taxes(fy="2026-27", user_id=1, db_path=None):
    """
    Educational Indian Capital Gains & Dividend Tax Estimator using FIFO lot matching
    and effective-date configurable rules from `tax_rules`.
    """
    fy_start, fy_end = get_fy_bounds(fy)
    rules = list_tax_rules(db_path=db_path)

    conn = get_connection(db_path)
    try:
        stock_txs = [dict(r) for r in conn.execute(
            "SELECT * FROM stock_transactions WHERE user_id=? ORDER BY timestamp ASC, id ASC", (user_id,)
        ).fetchall()]
        mf_txs = [dict(r) for r in conn.execute(
            "SELECT * FROM mutual_fund_transactions WHERE user_id=? ORDER BY timestamp ASC, id ASC", (user_id,)
        ).fetchall()]
        divs = [dict(r) for r in conn.execute(
            "SELECT * FROM dividends WHERE user_id=? ORDER BY ex_date ASC, id ASC", (user_id,)
        ).fetchall()]
    finally:
        conn.close()

    cg_rows = []
    manual_review_flags = []
    stcg_total = 0.0
    ltcg_total = 0.0
    intraday_pnl_total = 0.0

    # 1. FIFO matching for Equity Delivery (CNC) & ETFs
    buy_lots = {}  # symbol -> deque of {date, qty, price, chg_per_unit}
    for tx in stock_txs:
        tx_date = parse_iso_date(tx["timestamp"])
        sym = tx["symbol"]
        prod = tx["product"].upper()

        if prod == "MIS":
            if fy_start <= tx_date <= fy_end and float(tx["realized_pnl"]) != 0:
                intraday_pnl_total += float(tx["realized_pnl"])
            continue

        qty = float(tx["qty"])
        price = float(tx["price"])
        chg = float(tx["charges"] or 0.0)

        if tx["side"].upper() == "BUY":
            buy_lots.setdefault(sym, deque()).append({
                "date": tx_date, "qty": qty, "price": price, "chg_per_unit": (chg / qty) if qty else 0.0
            })
        elif tx["side"].upper() == "SELL":
            rem_sell = qty
            sell_chg_per_unit = (chg / qty) if qty else 0.0
            lots = buy_lots.get(sym, deque())

            while rem_sell > 1e-6 and lots:
                lot = lots[0]
                matched = min(rem_sell, lot["qty"])
                holding_days = max(0, (tx_date - lot["date"]).days)

                if fy_start <= tx_date <= fy_end:
                    cat = "EQUITY_ETF" if is_etf_symbol(sym) else "EQUITY_DELIVERY"
                    rule = _find_applicable_rule(rules, cat, holding_days, tx_date.isoformat())
                    sale_proceeds = round(matched * price, 2)
                    cost_acq = round(matched * lot["price"], 2)
                    expenses = round(matched * (lot["chg_per_unit"] + sell_chg_per_unit), 2)
                    gain = round(sale_proceeds - cost_acq - expenses, 2)
                    gtype = rule["gain_type"] if rule else "UNCLASSIFIED"
                    rate = rule["tax_rate_pct"] if rule else None
                    needs_review = (rule is None) or (not rule["is_verified"])
                    if needs_review:
                        manual_review_flags.append(f"No verified rule for {sym} sold on {tx_date.isoformat()}.")
                    if gtype == "STCG":
                        stcg_total += gain
                    elif gtype == "LTCG":
                        ltcg_total += gain

                    cg_rows.append({
                        "asset_category": cat,
                        "symbol": sym,
                        "buy_date": lot["date"].isoformat(),
                        "sale_date": tx_date.isoformat(),
                        "holding_days": holding_days,
                        "qty": round(matched, 4),
                        "cost_of_acquisition": cost_acq,
                        "sale_proceeds": sale_proceeds,
                        "expenses": expenses,
                        "capital_gain": gain,
                        "gain_type": gtype,
                        "tax_rate_pct": rate,
                        "rule_ref": rule["source_ref"] if rule else "Manual Review Required",
                    })

                lot["qty"] -= matched
                rem_sell -= matched
                if lot["qty"] <= 1e-6:
                    lots.popleft()

            if rem_sell > 1e-6 and fy_start <= tx_date <= fy_end:
                manual_review_flags.append(f"Unmatched sell quantity ({rem_sell}) for {sym} on {tx_date.isoformat()} (missing buy lot).")

    # 2. FIFO matching for Mutual Funds
    mf_lots = {}
    for tx in mf_txs:
        tx_date = parse_iso_date(tx["timestamp"])
        code = tx["scheme_code"]
        units = float(tx["units"])
        nav = float(tx["nav"])
        chg = float(tx["charges"] or 0.0)

        if tx["side"].upper() == "BUY":
            mf_lots.setdefault(code, deque()).append({
                "date": tx_date, "units": units, "nav": nav, "chg_per_unit": (chg / units) if units else 0.0
            })
        elif tx["side"].upper() == "SELL":
            rem_u = units
            sell_chg_per_unit = (chg / units) if units else 0.0
            lots = mf_lots.get(code, deque())
            while rem_u > 1e-6 and lots:
                lot = lots[0]
                matched = min(rem_u, lot["units"])
                holding_days = max(0, (tx_date - lot["date"]).days)

                if fy_start <= tx_date <= fy_end:
                    cat = "MUTUAL_FUND_EQUITY"
                    rule = _find_applicable_rule(rules, cat, holding_days, tx_date.isoformat())
                    sale_proceeds = round(matched * nav, 2)
                    cost_acq = round(matched * lot["nav"], 2)
                    expenses = round(matched * (lot["chg_per_unit"] + sell_chg_per_unit), 2)
                    gain = round(sale_proceeds - cost_acq - expenses, 2)
                    gtype = rule["gain_type"] if rule else "UNCLASSIFIED"
                    if gtype == "STCG":
                        stcg_total += gain
                    elif gtype == "LTCG":
                        ltcg_total += gain
                    cg_rows.append({
                        "asset_category": cat,
                        "symbol": f"MF:{code} ({tx['scheme_name'][:24]})",
                        "buy_date": lot["date"].isoformat(),
                        "sale_date": tx_date.isoformat(),
                        "holding_days": holding_days,
                        "qty": round(matched, 4),
                        "cost_of_acquisition": cost_acq,
                        "sale_proceeds": sale_proceeds,
                        "expenses": expenses,
                        "capital_gain": gain,
                        "gain_type": gtype,
                        "tax_rate_pct": rule["tax_rate_pct"] if rule else None,
                        "rule_ref": rule["source_ref"] if rule else "Manual Review Required",
                    })
                lot["units"] -= matched
                rem_u -= matched
                if lot["units"] <= 1e-6:
                    lots.popleft()

    # 3. Dividend income in FY
    fy_divs = []
    div_total = 0.0
    for d in divs:
        ex_d = parse_iso_date(d["ex_date"])
        if fy_start <= ex_d <= fy_end:
            div_total += float(d["total_amount"])
            fy_divs.append(d)

    # 4. Compute indicative taxes from active rules
    stcg_rule = _find_applicable_rule(rules, "EQUITY_DELIVERY", 100, fy_end.isoformat())
    ltcg_rule = _find_applicable_rule(rules, "EQUITY_DELIVERY", 400, fy_end.isoformat())
    stcg_rate = stcg_rule["tax_rate_pct"] if stcg_rule else 20.0
    ltcg_rate = ltcg_rule["tax_rate_pct"] if ltcg_rule else 12.5
    ltcg_exemption = ltcg_rule["exemption_limit"] if ltcg_rule else 125000.0

    stcg_total = round(stcg_total, 2)
    ltcg_total = round(ltcg_total, 2)
    taxable_stcg = max(0.0, stcg_total)
    taxable_ltcg = max(0.0, round(ltcg_total - ltcg_exemption, 2))
    est_stcg_tax = round(taxable_stcg * (stcg_rate / 100.0), 2)
    est_ltcg_tax = round(taxable_ltcg * (ltcg_rate / 100.0), 2)

    if intraday_pnl_total != 0:
        manual_review_flags.append("Intraday (MIS) P&L is classified as Speculative Business Income (taxed at slab rate).")
    if div_total > 0:
        manual_review_flags.append("Dividend income is taxable under Income from Other Sources at your applicable slab rate.")

    return {
        "ok": True,
        "financial_year": fy,
        "fy_start": fy_start.isoformat(),
        "fy_end": fy_end.isoformat(),
        "summary": {
            "stcg_gain": stcg_total,
            "stcg_rate_pct": stcg_rate,
            "est_stcg_tax": est_stcg_tax,
            "ltcg_gain": ltcg_total,
            "ltcg_exemption": ltcg_exemption,
            "taxable_ltcg": taxable_ltcg,
            "ltcg_rate_pct": ltcg_rate,
            "est_ltcg_tax": est_ltcg_tax,
            "total_est_cg_tax": round(est_stcg_tax + est_ltcg_tax, 2),
            "intraday_speculative_pnl": round(intraday_pnl_total, 2),
            "dividend_income": round(div_total, 2),
        },
        "transactions": cg_rows,
        "dividends": fy_divs,
        "manual_review_flags": manual_review_flags,
        "rules_applied": rules,
        "disclaimer": "Educational indicative tax estimate only (excludes surcharge & 4% health/education cess). Not a tax filing service or professional CA/tax opinion.",
    }

def save_tax_report(fy, user_id=1, db_path=None):
    report = estimate_indian_taxes(fy=fy, user_id=user_id, db_path=db_path)
    with db_transaction(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO tax_reports (user_id, financial_year, report_json, created_at) VALUES (?, ?, ?, ?)",
            (user_id, fy, json.dumps(report["summary"]), utc_now_iso()),
        )
        rep_id = cur.lastrowid
    return True, f"Saved indicative FY {fy} tax report (#{rep_id})."


def mark_tax_paid(fy, amount, challan_note="", user_id=1, db_path=None):
    """Virtual simulator action: deducts estimated tax from virtual cash and logs TAX_PAID in cash ledger."""
    amt = round(float(amount or 0), 2)
    if amt <= 0:
        return False, "Tax payment amount must be positive."
    ts = utc_now_iso()
    with db_transaction(db_path) as conn:
        acc = conn.execute("SELECT cash FROM account WHERE user_id=?", (user_id,)).fetchone()
        if not acc or float(acc["cash"]) < amt:
            return False, "Insufficient virtual cash to mark this tax as paid."
        new_cash = round(float(acc["cash"]) - amt, 2)
        conn.execute("UPDATE account SET cash=? WHERE user_id=?", (new_cash, user_id))
        note = f"Virtual Tax Paid (FY {fy})" + (f" - {challan_note}" if challan_note else "")
        conn.execute(
            "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (?, ?, 'TAX_PAID', ?, ?, ?)",
            (user_id, ts, -amt, new_cash, note),
        )
    return True, f"Marked ₹{amt:,.2f} virtual tax paid for FY {fy} (deducted from virtual cash)."

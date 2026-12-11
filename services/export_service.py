import io
import csv
import datetime
import openpyxl
from openpyxl.styles import Font, PatternFill
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from database.connection import get_connection, utc_now_iso
from services.tax_engine import estimate_indian_taxes

def _fetch_report_rows(report_type, user_id=1, side_filter="ALL", fy="2026-27", db_path=None):
    """Return (title, headers, rows) for any supported TradeSim report."""
    conn = get_connection(db_path)
    try:
        if report_type == "holdings_stocks":
            rows = conn.execute("SELECT symbol, name, qty, avg_price FROM holdings WHERE user_id=? ORDER BY symbol", (user_id,)).fetchall()
            headers = ["Symbol", "Name", "Quantity", "Avg Price (INR)", "Invested Value (INR)"]
            data = [[r["symbol"], r["name"], r["qty"], round(r["avg_price"], 2), round(r["qty"] * r["avg_price"], 2)] for r in rows]
            return "TradeSim India - Equity & ETF Holdings", headers, data

        elif report_type == "holdings_mf":
            rows = conn.execute("SELECT scheme_code, scheme_name, units, avg_nav FROM mf_holdings WHERE user_id=? ORDER BY scheme_name", (user_id,)).fetchall()
            headers = ["Scheme Code", "Scheme Name", "Units", "Avg NAV (INR)", "Invested Value (INR)"]
            data = [[r["scheme_code"], r["scheme_name"], round(r["units"], 4), round(r["avg_nav"], 2), round(r["units"] * r["avg_nav"], 2)] for r in rows]
            return "TradeSim India - Mutual Fund Holdings", headers, data

        elif report_type == "orders":
            sql = "SELECT timestamp, asset_type, symbol, side, product, order_type, qty, price, charges, realized_pnl, status, note FROM orders WHERE user_id=?"
            params = [user_id]
            sf = (side_filter or "ALL").upper()
            if sf in ("BUY", "SELL"):
                sql += " AND side=?"
                params.append(sf)
            elif sf in ("CNC", "MIS", "MF"):
                sql += " AND product=?"
                params.append(sf)
            sql += " ORDER BY id DESC"
            rows = conn.execute(sql, params).fetchall()
            headers = ["Timestamp (UTC)", "Asset", "Symbol", "Side", "Product", "Type", "Qty", "Price (INR)", "Charges (INR)", "Realized P&L (INR)", "Status", "Note"]
            data = [[r["timestamp"], r["asset_type"], r["symbol"], r["side"], r["product"], r["order_type"], r["qty"], r["price"], r["charges"], r["realized_pnl"], r["status"], r["note"] or ""] for r in rows]
            return f"TradeSim India - Orders & Trade Journal ({sf})", headers, data

        elif report_type == "cash_ledger":
            rows = conn.execute("SELECT timestamp, tx_type, amount, balance_after, note FROM cash_transactions WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()
            headers = ["Timestamp (UTC)", "Type", "Amount (INR)", "Balance After (INR)", "Note"]
            data = [[r["timestamp"], r["tx_type"], r["amount"], r["balance_after"], r["note"] or ""] for r in rows]
            return "TradeSim India - Cash Ledger Statement", headers, data

        elif report_type == "tax_statement":
            rep = estimate_indian_taxes(fy=fy, user_id=user_id, db_path=db_path)
            headers = ["Symbol", "Category", "Buy Date", "Sale Date", "Holding Days", "Qty", "Cost (INR)", "Proceeds (INR)", "Expenses (INR)", "Capital Gain (INR)", "Gain Type", "Tax Rate %"]
            data = [[
                t["symbol"], t["asset_category"], t["buy_date"], t["sale_date"], t["holding_days"],
                t["qty"], t["cost_of_acquisition"], t["sale_proceeds"], t["expenses"],
                t["capital_gain"], t["gain_type"], t["tax_rate_pct"] if t["tax_rate_pct"] is not None else "Slab"
            ] for t in rep["transactions"]]
            return f"TradeSim India - Capital Gains Tax Statement (FY {fy})", headers, data

        elif report_type == "backtest_runs":
            rows = conn.execute("SELECT created_at, symbol, strategy, metrics_json FROM backtest_runs WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()
            import json
            headers = ["Date (UTC)", "Symbol", "Strategy", "Return %", "Benchmark %", "Win Rate %", "Trades", "Max DD %"]
            data = []
            for r in rows:
                m = json.loads(r["metrics_json"])
                data.append([r["created_at"][:10], r["symbol"], r["strategy"], m.get("total_return_pct"), m.get("benchmark_return_pct"), m.get("win_rate_pct"), m.get("num_trades"), m.get("max_drawdown_pct")])
            return "TradeSim India - Backtesting History", headers, data

        else:  # portfolio_full
            acc = conn.execute("SELECT cash, initial_capital FROM account WHERE user_id=?", (user_id,)).fetchone()
            h_rows = conn.execute("SELECT symbol, qty, avg_price FROM holdings WHERE user_id=?", (user_id,)).fetchall()
            m_rows = conn.execute("SELECT scheme_code, scheme_name, units, avg_nav FROM mf_holdings WHERE user_id=?", (user_id,)).fetchall()
            headers = ["Category", "Instrument", "Quantity / Units", "Avg Cost (INR)", "Invested Value (INR)"]
            data = [["CASH", "Available Virtual Cash", 1, round(acc["cash"], 2) if acc else 0, round(acc["cash"], 2) if acc else 0]]
            for h in h_rows:
                data.append(["STOCK/ETF", h["symbol"], h["qty"], round(h["avg_price"], 2), round(h["qty"] * h["avg_price"], 2)])
            for m in m_rows:
                data.append(["MUTUAL_FUND", f"{m['scheme_code']} - {m['scheme_name'][:35]}", round(m["units"], 4), round(m["avg_nav"], 2), round(m["units"] * m["avg_nav"], 2)])
            return "TradeSim India - Full Portfolio Statement", headers, data
    finally:
        conn.close()

def generate_export_bytes(report_type, fmt="csv", user_id=1, side_filter="ALL", fy="2026-27", db_path=None):
    """Generate native CSV, Excel (.xlsx), or PDF (.pdf) bytes for download."""
    fmt = (fmt or "csv").lower()
    title, headers, rows = _fetch_report_rows(report_type, user_id=user_id, side_filter=side_filter, fy=fy, db_path=db_path)

    if fmt == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = report_type[:30]
        ws.append([title])
        ws.append([f"Generated UTC: {utc_now_iso()}"])
        ws.append([])
        ws.append(headers)
        header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=4, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"TradeSim_{report_type}.xlsx"

    elif fmt == "pdf":
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24)
        styles = getSampleStyleSheet()
        elements = [
            Paragraph(f"<b>{title}</b>", styles["Title"]),
            Paragraph(f"Generated: {utc_now_iso()} | Educational / Paper-Trading Statement", styles["Normal"]),
            Spacer(1, 12),
        ]
        table_data = [headers] + ([[str(c)[:38] for c in r] for r in rows] if rows else [["No records available"] + [""] * (len(headers) - 1)])
        t = Table(table_data, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
        ]))
        elements.append(t)
        doc.build(elements)
        return buf.getvalue(), "application/pdf", f"TradeSim_{report_type}.pdf"

    else:  # csv
        s_buf = io.StringIO()
        writer = csv.writer(s_buf)
        writer.writerow(headers)
        writer.writerows(rows)
        return s_buf.getvalue().encode("utf-8"), "text/csv", f"TradeSim_{report_type}.csv"

import json
import threading
import time
from config import Config
from database.connection import db_transaction, get_connection, utc_now_iso
from database.migrations import create_database_backup
from services.charges import calculate_charges
from services.market_data import get_quote

_worker_lock = threading.Lock()
_worker_started = False

def _log_audit(conn, action, details, user_id=1):
    conn.execute(
        "INSERT INTO audit_logs (user_id, timestamp, action, details) VALUES (?, ?, ?, ?)",
        (user_id, utc_now_iso(), action, json.dumps(details) if isinstance(details, dict) else str(details)),
    )

def execute_stock_order_atomic(
    symbol, name, side, product, order_type, qty, exec_price,
    trigger_price=0.0, note="", client_order_id=None, pending_order_id=None, user_id=1, db_path=None
):
    """Atomic stock order execution with per-user isolation, idempotency, ledger entries, and audit logging."""
    symbol = symbol.strip().upper()
    side = side.upper()
    product = product.upper()
    order_type = order_type.upper()
    qty = int(qty)
    user_id = int(user_id)

    if qty <= 0 or exec_price <= 0:
        return False, "Quantity and execution price must be greater than 0."

    chg = calculate_charges(symbol, side, product, qty, exec_price, db_path=db_path)
    total_chg = chg["total"]
    val = qty * exec_price

    with db_transaction(db_path) as conn:
        # Duplicate / idempotency check (scoped per user)
        if client_order_id and not pending_order_id:
            dup = conn.execute(
                "SELECT id, status FROM orders WHERE client_order_id=? AND user_id=?",
                (client_order_id, user_id),
            ).fetchone()
            if dup:
                return False, f"Duplicate order ignored (already recorded as order #{dup['id']} - {dup['status']})."

        if pending_order_id:
            p_row = conn.execute(
                "SELECT status, user_id FROM orders WHERE id=? AND user_id=?",
                (pending_order_id, user_id),
            ).fetchone()
            if not p_row or p_row["status"] != "PENDING":
                return False, "Pending order already executed or cancelled."

        acc = conn.execute("SELECT * FROM account WHERE user_id=?", (user_id,)).fetchone()
        if not acc:
            return False, "User trading account not found."
        cash = float(acc["cash"])
        realized_pnl = 0.0
        cash_delta = 0.0

        if product == "CNC":
            row = conn.execute("SELECT * FROM holdings WHERE user_id=? AND symbol=?", (user_id, symbol)).fetchone()
            if side == "BUY":
                needed = val + total_chg
                if cash < needed:
                    return False, f"Insufficient virtual cash. Need ₹{needed:,.2f}, have ₹{cash:,.2f}."
                cash_delta = -needed
                cash += cash_delta
                if row:
                    new_qty = row["qty"] + qty
                    new_avg = ((row["qty"] * row["avg_price"]) + val) / new_qty
                    conn.execute("UPDATE holdings SET qty=?, avg_price=?, name=? WHERE user_id=? AND symbol=?", (new_qty, new_avg, name, user_id, symbol))
                else:
                    conn.execute("INSERT INTO holdings (user_id, symbol, name, qty, avg_price) VALUES (?, ?, ?, ?, ?)", (user_id, symbol, name, qty, exec_price))
            else:  # SELL CNC
                if not row or row["qty"] < qty:
                    return False, f"Insufficient delivery shares. You hold {row['qty'] if row else 0} shares of {symbol}."
                realized_pnl = round((exec_price - row["avg_price"]) * qty - total_chg, 2)
                cash_delta = val - total_chg
                cash += cash_delta
                rem = row["qty"] - qty
                if rem == 0:
                    conn.execute("DELETE FROM holdings WHERE user_id=? AND symbol=?", (user_id, symbol))
                else:
                    conn.execute("UPDATE holdings SET qty=? WHERE user_id=? AND symbol=?", (rem, user_id, symbol))
        else:  # MIS INTRADAY
            row = conn.execute("SELECT * FROM positions WHERE user_id=? AND symbol=?", (user_id, symbol)).fetchone()
            cur_qty = row["qty"] if row else 0
            cur_avg = row["avg_price"] if row else 0.0

            if side == "BUY":
                if cur_qty >= 0:
                    needed = val + total_chg
                    if cash < needed:
                        return False, f"Insufficient cash for MIS Buy. Need ₹{needed:,.2f}."
                    cash_delta = -needed
                    cash += cash_delta
                    new_qty = cur_qty + qty
                    new_avg = ((cur_qty * cur_avg) + val) / new_qty
                    conn.execute("INSERT OR REPLACE INTO positions (user_id, symbol, name, qty, avg_price) VALUES (?, ?, ?, ?, ?)", (user_id, symbol, name, new_qty, new_avg))
                else:
                    cover_qty = min(qty, abs(cur_qty))
                    extra_long = qty - cover_qty
                    pnl_cover = (cur_avg - exec_price) * cover_qty
                    realized_pnl = round(pnl_cover - total_chg, 2)
                    cash_delta = (cover_qty * cur_avg) + pnl_cover - total_chg
                    cash += cash_delta
                    if extra_long > 0:
                        if cash < extra_long * exec_price:
                            return False, "Insufficient cash to flip Short to Long."
                        cash -= extra_long * exec_price
                        cash_delta -= extra_long * exec_price
                        conn.execute("UPDATE positions SET qty=?, avg_price=? WHERE user_id=? AND symbol=?", (extra_long, exec_price, user_id, symbol))
                    else:
                        rem = cur_qty + cover_qty
                        if rem == 0:
                            conn.execute("DELETE FROM positions WHERE user_id=? AND symbol=?", (user_id, symbol))
                        else:
                            conn.execute("UPDATE positions SET qty=? WHERE user_id=? AND symbol=?", (rem, user_id, symbol))
            else:  # SELL MIS
                if cur_qty <= 0:
                    needed = val + total_chg
                    if cash < needed:
                        return False, f"Insufficient cash margin for Intraday Short. Need ₹{needed:,.2f}."
                    cash_delta = -needed
                    cash += cash_delta
                    new_qty = cur_qty - qty
                    new_avg = ((abs(cur_qty) * cur_avg) + val) / abs(new_qty)
                    conn.execute("INSERT OR REPLACE INTO positions (user_id, symbol, name, qty, avg_price) VALUES (?, ?, ?, ?, ?)", (user_id, symbol, name, new_qty, new_avg))
                else:
                    close_qty = min(qty, cur_qty)
                    extra_short = qty - close_qty
                    pnl_close = (exec_price - cur_avg) * close_qty
                    realized_pnl = round(pnl_close - total_chg, 2)
                    cash_delta = (close_qty * exec_price) - total_chg
                    cash += cash_delta
                    if extra_short > 0:
                        if cash < extra_short * exec_price:
                            return False, "Insufficient cash to flip Long to Short."
                        cash -= extra_short * exec_price
                        cash_delta -= extra_short * exec_price
                        conn.execute("UPDATE positions SET qty=?, avg_price=? WHERE user_id=? AND symbol=?", (-extra_short, exec_price, user_id, symbol))
                    else:
                        rem = cur_qty - close_qty
                        if rem == 0:
                            conn.execute("DELETE FROM positions WHERE user_id=? AND symbol=?", (user_id, symbol))
                        else:
                            conn.execute("UPDATE positions SET qty=? WHERE user_id=? AND symbol=?", (rem, user_id, symbol))

        cash = round(cash, 2)
        conn.execute("UPDATE account SET cash=? WHERE user_id=?", (cash, user_id))
        ts = utc_now_iso()

        if pending_order_id:
            conn.execute(
                "UPDATE orders SET timestamp=?, price=?, charges=?, charge_breakdown=?, realized_pnl=?, status='EXECUTED' WHERE id=? AND user_id=?",
                (ts, exec_price, total_chg, json.dumps(chg), realized_pnl, pending_order_id, user_id),
            )
            order_id = pending_order_id
        else:
            cur = conn.execute(
                """INSERT INTO orders (user_id, timestamp, asset_type, symbol, name, side, product, order_type, qty, price, trigger_price, charges, charge_breakdown, realized_pnl, status, note, client_order_id)
                   VALUES (?, ?, 'STOCK', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'EXECUTED', ?, ?)""",
                (user_id, ts, symbol, name, side, product, order_type, qty, exec_price, trigger_price, total_chg, json.dumps(chg), realized_pnl, note, client_order_id),
            )
            order_id = cur.lastrowid

        conn.execute(
            """INSERT INTO stock_transactions (user_id, order_id, timestamp, symbol, side, product, qty, price, charges, realized_pnl)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, order_id, ts, symbol, side, product, qty, exec_price, total_chg, realized_pnl),
        )
        conn.execute(
            """INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, reference_order_id, note)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, ts, f"TRADE_{side}_{product}", round(cash_delta, 2), cash, order_id, f"{side} {qty} {symbol} @ ₹{exec_price:,.2f}"),
        )
        _log_audit(conn, "ORDER_EXECUTED", {"order_id": order_id, "symbol": symbol, "side": side, "product": product, "qty": qty, "price": exec_price}, user_id=user_id)

    return True, f"Order Executed: {side} {qty} {symbol} @ ₹{exec_price:,.2f} (Charges: ₹{total_chg:,.2f})"

def place_pending_order(symbol, name, side, product, order_type, qty, trigger_price, note="", client_order_id=None, user_id=1, db_path=None):
    ts = utc_now_iso()
    user_id = int(user_id)
    with db_transaction(db_path) as conn:
        if client_order_id:
            dup = conn.execute("SELECT id, status FROM orders WHERE client_order_id=? AND user_id=?", (client_order_id, user_id)).fetchone()
            if dup:
                return False, f"Duplicate order ignored (order #{dup['id']})."
        cur = conn.execute(
            """INSERT INTO orders (user_id, timestamp, asset_type, symbol, name, side, product, order_type, qty, price, trigger_price, charges, charge_breakdown, realized_pnl, status, note, client_order_id)
               VALUES (?, ?, 'STOCK', ?, ?, ?, ?, ?, ?, 0, ?, 0, '{}', 0, 'PENDING', ?, ?)""",
            (user_id, ts, symbol.upper(), name, side.upper(), product.upper(), order_type.upper(), int(qty), float(trigger_price), note, client_order_id),
        )
        _log_audit(conn, "ORDER_PENDING", {"order_id": cur.lastrowid, "symbol": symbol, "trigger": trigger_price}, user_id=user_id)
    return True, f"Pending {order_type} order placed: {side} {qty} {symbol} @ ₹{trigger_price:,.2f}"

def cancel_pending_order(order_id, user_id=1, db_path=None):
    user_id = int(user_id)
    with db_transaction(db_path) as conn:
        cur = conn.execute("UPDATE orders SET status='CANCELLED' WHERE id=? AND user_id=? AND status='PENDING'", (order_id, user_id))
        if cur.rowcount == 0:
            return False, "Order is not pending, does not exist, or belongs to another account."
        _log_audit(conn, "ORDER_CANCELLED", {"order_id": order_id}, user_id=user_id)
    return True, "Pending order cancelled."

def check_and_trigger_pending_orders(user_id=None, db_path=None):
    """Thread-safe check of PENDING orders (for a specific user or all users in background worker)."""
    if not _worker_lock.acquire(blocking=False):
        return []
    triggered_msgs = []
    try:
        conn = get_connection(db_path)
        if user_id is not None:
            pending = conn.execute("SELECT * FROM orders WHERE status='PENDING' AND user_id=?", (int(user_id),)).fetchall()
        else:
            pending = conn.execute("SELECT * FROM orders WHERE status='PENDING'").fetchall()
        conn.close()

        for o in pending:
            q = get_quote(o["symbol"], db_path=db_path)
            if not q or not q.get("price"):
                continue
            live_price = q["price"]
            tp = float(o["trigger_price"])
            hit = (
                (o["order_type"] == "LIMIT" and o["side"] == "BUY" and live_price <= tp) or
                (o["order_type"] == "LIMIT" and o["side"] == "SELL" and live_price >= tp) or
                (o["order_type"] == "SL" and o["side"] == "BUY" and live_price >= tp) or
                (o["order_type"] == "SL" and o["side"] == "SELL" and live_price <= tp)
            )
            if hit:
                ok, msg = execute_stock_order_atomic(
                    o["symbol"], o["name"], o["side"], o["product"], o["order_type"],
                    o["qty"], live_price, trigger_price=tp, note=o["note"],
                    pending_order_id=o["id"], user_id=o["user_id"], db_path=db_path
                )
                if ok:
                    triggered_msgs.append(msg)
    finally:
        _worker_lock.release()
    return triggered_msgs

def execute_mf_order_atomic(scheme_code, scheme_name, side, amount, nav, note="", user_id=1, db_path=None):
    code = str(scheme_code).strip()
    side = side.upper()
    amount = float(amount)
    nav = float(nav)
    user_id = int(user_id)
    if amount <= 0 or nav <= 0:
        return False, "Invalid amount or NAV."

    chg = calculate_charges(code, side, "MF", 1, amount, db_path=db_path)
    total_chg = chg["total"]
    units = round(amount / nav, 4)

    with db_transaction(db_path) as conn:
        acc = conn.execute("SELECT * FROM account WHERE user_id=?", (user_id,)).fetchone()
        if not acc:
            return False, "User trading account not found."
        cash = float(acc["cash"])
        row = conn.execute("SELECT * FROM mf_holdings WHERE user_id=? AND scheme_code=?", (user_id, code)).fetchone()
        realized_pnl = 0.0
        cash_delta = 0.0

        if side == "BUY":
            needed = amount + total_chg
            if cash < needed:
                return False, "Insufficient virtual cash."
            cash_delta = -needed
            cash += cash_delta
            if row:
                new_u = row["units"] + units
                new_avg = ((row["units"] * row["avg_nav"]) + amount) / new_u
                conn.execute("UPDATE mf_holdings SET units=?, avg_nav=? WHERE user_id=? AND scheme_code=?", (new_u, new_avg, user_id, code))
            else:
                conn.execute("INSERT INTO mf_holdings (user_id, scheme_code, scheme_name, units, avg_nav) VALUES (?, ?, ?, ?, ?)", (user_id, code, scheme_name, units, nav))
        else:
            if not row or (row["units"] * nav) < amount - 1:
                return False, "Insufficient Mutual Fund units to redeem."
            redeem_u = min(row["units"], units)
            realized_pnl = round((nav - row["avg_nav"]) * redeem_u, 2)
            cash_delta = round(redeem_u * nav, 2)
            cash += cash_delta
            rem = round(row["units"] - redeem_u, 4)
            if rem <= 0.001:
                conn.execute("DELETE FROM mf_holdings WHERE user_id=? AND scheme_code=?", (user_id, code))
            else:
                conn.execute("UPDATE mf_holdings SET units=? WHERE user_id=? AND scheme_code=?", (rem, user_id, code))

        cash = round(cash, 2)
        conn.execute("UPDATE account SET cash=? WHERE user_id=?", (cash, user_id))
        ts = utc_now_iso()
        cur = conn.execute(
            """INSERT INTO orders (user_id, timestamp, asset_type, symbol, name, side, product, order_type, qty, price, trigger_price, charges, charge_breakdown, realized_pnl, status, note)
               VALUES (?, ?, 'MF', ?, ?, ?, 'MF', 'MARKET', ?, ?, 0, ?, ?, ?, 'EXECUTED', ?)""",
            (user_id, ts, code, scheme_name, side, units, nav, total_chg, json.dumps(chg), realized_pnl, note),
        )
        order_id = cur.lastrowid
        conn.execute(
            """INSERT INTO mutual_fund_transactions (user_id, order_id, timestamp, scheme_code, scheme_name, side, units, nav, amount, charges, realized_pnl)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, order_id, ts, code, scheme_name, side, units, nav, amount, total_chg, realized_pnl),
        )
        conn.execute(
            """INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, reference_order_id, note)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, ts, f"MF_{side}", round(cash_delta, 2), cash, order_id, f"MF {side} {scheme_name[:40]}"),
        )
        _log_audit(conn, "MF_EXECUTED", {"order_id": order_id, "scheme_code": code, "side": side, "amount": amount}, user_id=user_id)

    return True, f"MF {side} Executed: {units} units of {scheme_name[:30]} @ NAV ₹{nav}"

def manage_virtual_funds(action, amount, user_id=1, db_path=None):
    """Handles per-user deposits, withdrawals, and safe account resets (with automatic backup)."""
    amt = float(amount or 0)
    user_id = int(user_id)
    ts = utc_now_iso()
    if action == "add":
        if amt <= 0:
            return False, "Deposit amount must be positive."
        with db_transaction(db_path) as conn:
            acc = conn.execute("SELECT cash FROM account WHERE user_id=?", (user_id,)).fetchone()
            if not acc:
                return False, "Account not found."
            new_cash = round(float(acc["cash"]) + amt, 2)
            conn.execute("UPDATE account SET cash=? WHERE user_id=?", (new_cash, user_id))
            conn.execute(
                "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (?, ?, 'DEPOSIT', ?, ?, 'Virtual Cash Deposit')",
                (user_id, ts, amt, new_cash),
            )
            _log_audit(conn, "CASH_DEPOSIT", {"amount": amt, "balance_after": new_cash}, user_id=user_id)
        return True, f"Deposited ₹{amt:,.2f} (recorded in cash ledger)."
    elif action == "withdraw":
        if amt <= 0:
            return False, "Withdrawal amount must be positive."
        with db_transaction(db_path) as conn:
            acc = conn.execute("SELECT cash FROM account WHERE user_id=?", (user_id,)).fetchone()
            if not acc or float(acc["cash"]) < amt:
                return False, "Insufficient cash for withdrawal."
            new_cash = round(float(acc["cash"]) - amt, 2)
            conn.execute("UPDATE account SET cash=? WHERE user_id=?", (new_cash, user_id))
            conn.execute(
                "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (?, ?, 'WITHDRAWAL', ?, ?, 'Virtual Cash Withdrawal')",
                (user_id, ts, -amt, new_cash),
            )
            _log_audit(conn, "CASH_WITHDRAWAL", {"amount": amt, "balance_after": new_cash}, user_id=user_id)
        return True, f"Withdrew ₹{amt:,.2f}."
    elif action == "reset":
        backup_path = create_database_backup(db_path, tag=f"pre_reset_u{user_id}")
        cap = amt if amt > 0 else 500000.0
        nifty_q = get_quote("^NSEI", db_path=db_path)
        nifty_start = nifty_q["price"] if nifty_q else 24000.0
        with db_transaction(db_path) as conn:
            conn.execute("DELETE FROM holdings WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM positions WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM mf_holdings WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM orders WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM stock_transactions WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM mutual_fund_transactions WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM cash_transactions WHERE user_id=?", (user_id,))
            conn.execute(
                "UPDATE account SET cash=?, initial_capital=?, created_at=?, nifty_start_price=? WHERE user_id=?",
                (cap, cap, ts, nifty_start, user_id),
            )
            conn.execute(
                "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (?, ?, 'DEPOSIT', ?, ?, 'Account Reset Capital')",
                (user_id, ts, cap, cap),
            )
            _log_audit(conn, "ACCOUNT_RESET", {"capital": cap, "backup": backup_path}, user_id=user_id)
        return True, f"Account reset to ₹{cap:,.2f}. Automatic backup saved."
    return False, "Unknown fund action."

def start_pending_order_worker():
    global _worker_started
    if _worker_started or not Config.ENABLE_ORDER_WORKER:
        return
    _worker_started = True

    def _loop():
        while True:
            try:
                check_and_trigger_pending_orders()
            except Exception:
                pass
            time.sleep(Config.ORDER_WORKER_INTERVAL_SECONDS)

    t = threading.Thread(target=_loop, daemon=True, name="PendingOrderWorker")
    t.start()

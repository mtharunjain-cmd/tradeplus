from database.connection import get_connection

def get_fee_rule(product, exchange="NSE", broker_name="Groww", db_path=None):
    conn = get_connection(db_path)
    try:
        exch_key = "ALL" if product == "MF" else exchange.upper()
        row = conn.execute(
            """SELECT * FROM fee_schedule
               WHERE broker_name=? AND product=? AND exchange=? AND is_active=1
               ORDER BY effective_from DESC LIMIT 1""",
            (broker_name, product.upper(), exch_key),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()

def list_fee_schedules(db_path=None):
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM fee_schedule WHERE is_active=1 ORDER BY product, exchange").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

def calculate_charges(symbol, side, product, qty, price, broker_name="Groww", db_path=None):
    val = float(qty) * float(price)
    zero = {
        "total": 0.0, "brokerage": 0.0, "stt": 0.0, "exchange": 0.0,
        "sebi": 0.0, "ipft": 0.0, "stamp": 0.0, "dp": 0.0, "gst": 0.0,
        "broker": broker_name, "effective_from": None
    }
    if val <= 0:
        return zero

    exchange = "BSE" if symbol.upper().endswith(".BO") else "NSE"
    rule = get_fee_rule(product, exchange, broker_name=broker_name, db_path=db_path)
    if not rule:
        return zero

    side = side.upper()
    if product.upper() == "MF":
        stamp = round(val * rule["stamp_buy_pct"], 2) if side == "BUY" else 0.0
        zero["stamp"] = stamp
        zero["total"] = stamp
        zero["effective_from"] = rule["effective_from"]
        return zero

    raw_brok = max(rule["brokerage_min"], min(rule["brokerage_max"], val * rule["brokerage_pct"]))
    brokerage = round(min(raw_brok, val * rule["brokerage_sebi_cap_pct"]), 2)

    stt_rate = rule["stt_buy_pct"] if side == "BUY" else rule["stt_sell_pct"]
    stt = round(val * stt_rate, 2)
    stamp = round(val * rule["stamp_buy_pct"], 2) if side == "BUY" else 0.0

    dp = 0.0
    if side == "SELL" and rule["dp_sell_flat"] > 0:
        dp = rule["dp_sell_low_val_flat"] if val < rule["dp_low_val_threshold"] else rule["dp_sell_flat"]

    exchange_fee = round(val * rule["exchange_txn_pct"], 2)
    sebi = round(val * rule["sebi_pct"], 2)
    ipft = round(val * rule["ipft_pct"], 2)
    gst = round(rule["gst_pct"] * (brokerage + exchange_fee + sebi + ipft + dp), 2)
    total = round(brokerage + stt + exchange_fee + sebi + ipft + stamp + dp + gst, 2)

    return {
        "total": total,
        "brokerage": brokerage,
        "stt": stt,
        "exchange": exchange_fee,
        "sebi": sebi,
        "ipft": ipft,
        "stamp": stamp,
        "dp": dp,
        "gst": gst,
        "broker": rule["broker_name"],
        "effective_from": rule["effective_from"],
    }

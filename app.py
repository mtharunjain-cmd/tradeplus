import requests
from flask import Flask, request, jsonify, render_template, g, make_response, Response
from config import Config
from database.connection import get_connection
from database.migrations import run_migrations, create_database_backup, list_database_backups, restore_database_backup
from services.charges import calculate_charges, list_fee_schedules
from services.market_data import get_quote, get_mf_nav, get_chart_ohlc, get_provider_health
from services.portfolio_engine import get_dashboard_summary, record_dividend, get_asset_purchase_chart
from services.search_service import search_indian_stocks
from services.news_service import get_stock_news_and_events
from services.export_service import generate_export_bytes
from services.chatbot_service import answer_chatbot_query
from services.finpulse_service import calculate_finpulse_projection, SAMPLE_MOM_DISCLOSURES, compare_mom_csv_text
from services.learning_engine import get_learning_overview, mark_lesson_complete, submit_quiz
from services.tax_engine import list_tax_rules, estimate_indian_taxes, save_tax_report, mark_tax_paid
from services.backtest_engine import STRATEGIES, run_backtest, list_backtest_runs, get_backtest_run_detail, delete_backtest_run
from services.screener_engine import PREBUILT_SCREENS, run_screener, save_custom_screen, list_saved_screens, delete_saved_screen, get_stock_peer_comparison
from services.mutual_fund_data import get_mf_full_history, compute_mf_analytics, simulate_historical_sip, calculate_hypothetical_projection, compare_mutual_funds, get_mf_curated_brief, run_mf_screener, calculate_stepup_sip
from services.order_engine import (
    execute_stock_order_atomic,
    place_pending_order,
    cancel_pending_order,
    check_and_trigger_pending_orders,
    execute_mf_order_atomic,
    manage_virtual_funds,
    start_pending_order_worker,
)
from services.auth_service import (
    is_owner_password_set,
    is_auth_enforced,
    set_owner_password,
    register_user,
    login_user,
    validate_session,
    logout_session,
    verify_csrf,
    create_invite_code,
    create_password_reset_token,
    consume_password_reset_token,
    admin_list_users,
    admin_update_user,
    admin_list_invites,
    admin_get_audit_logs,
)

POPULAR_STOCKS = [
    {"symbol": "RELIANCE.NS", "name": "Reliance Industries"},
    {"symbol": "TCS.NS", "name": "Tata Consultancy Services"},
    {"symbol": "HDFCBANK.NS", "name": "HDFC Bank"},
    {"symbol": "INFY.NS", "name": "Infosys"},
    {"symbol": "ICICIBANK.NS", "name": "ICICI Bank"},
    {"symbol": "SBIN.NS", "name": "State Bank of India"},
    {"symbol": "ITC.NS", "name": "ITC Limited"},
    {"symbol": "TATAMOTORS.NS", "name": "Tata Motors"},
    {"symbol": "ZOMATO.NS", "name": "Eternal (Zomato)"},
    {"symbol": "NIFTYBEES.NS", "name": "Nippon India Nifty 50 BeES ETF"},
    {"symbol": "TATAGOLD.NS", "name": "Tata Gold ETF"},
    {"symbol": "BANKBEES.NS", "name": "Nippon India Bank BeES ETF"},
]

PUBLIC_API_PREFIXES = (
    "/api/system/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/owner-setup",
    "/api/auth/reset/",
    "/api/chart",
    "/api/charges",
    "/api/mf/search",
    "/api/mf/nav/",
    "/api/fees",
    "/api/tax/rules",
    "/api/search/stocks",
    "/api/news",
    "/api/finpulse/",
    "/api/cron/",
)

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    run_migrations()

    @app.before_request
    def enforce_auth_and_csrf():
        g.user_id = 1
        g.user_role = "admin"
        g.username = "owner"
        g.session_info = None

        token = request.cookies.get(Config.SESSION_COOKIE_NAME)
        sess = validate_session(token) if token else None
        if sess:
            g.user_id = sess["user_id"]
            g.user_role = sess["role"]
            g.username = sess["username"]
            g.session_info = sess

        path = request.path
        if not path.startswith("/api/"):
            return None

        # Public endpoints do not require session auth
        if any(path.startswith(p) for p in PUBLIC_API_PREFIXES):
            return None

        # Server-side auth enforcement when enabled or owner password is set
        if is_auth_enforced():
            if not sess:
                return jsonify({"ok": False, "error": "Authentication required. Please log in."}), 401
            # CSRF validation on mutating API requests
            if request.method in ("POST", "PUT", "DELETE", "PATCH"):
                csrf_hdr = request.headers.get("X-CSRF-Token", "")
                if not verify_csrf(sess, csrf_hdr):
                    return jsonify({"ok": False, "error": "Invalid or missing CSRF token."}), 403
        elif sess and request.method in ("POST", "PUT", "DELETE", "PATCH"):
            csrf_hdr = request.headers.get("X-CSRF-Token", "")
            if not verify_csrf(sess, csrf_hdr):
                return jsonify({"ok": False, "error": "Invalid or missing CSRF token."}), 403

        # Admin endpoint authorization
        if path.startswith("/api/admin/") and g.user_role != "admin":
            return jsonify({"ok": False, "error": "Forbidden: Admin privileges required."}), 403

        return None

    @app.after_request
    def add_security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return resp

    @app.route("/")
    def index():
        return render_template("index.html")

    # --- PHASE 7: AUTHENTICATION & ADMIN ENDPOINTS ---
    @app.route("/api/auth/status")
    def api_auth_status():
        enforced = is_auth_enforced()
        owner_has_pw = is_owner_password_set()
        if g.session_info:
            return jsonify({
                "authenticated": True,
                "auth_enforced": enforced,
                "owner_password_set": owner_has_pw,
                "csrf_token": g.session_info["csrf_token"],
                "user": {
                    "id": g.user_id,
                    "username": g.username,
                    "role": g.user_role,
                    "email": g.session_info.get("email"),
                },
            })
        return jsonify({
            "authenticated": not enforced,
            "auth_enforced": enforced,
            "owner_password_set": owner_has_pw,
            "csrf_token": None,
            "user": None if enforced else {"id": 1, "username": "owner", "role": "admin", "email": "owner@local"},
        })

    @app.route("/api/auth/owner-setup", methods=["POST"])
    def api_auth_owner_setup():
        if is_owner_password_set():
            return jsonify({"ok": False, "msg": "Owner password is already configured. Use Password Reset if needed."}), 400
        d = request.json or {}
        ok, msg = set_owner_password(str(d.get("password", "")))
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/api/auth/register", methods=["POST"])
    def api_auth_register():
        d = request.json or {}
        ok, msg, uid = register_user(
            d.get("username", ""),
            d.get("email", ""),
            d.get("password", ""),
            invite_code=d.get("invite_code"),
            starting_capital=float(d.get("starting_capital") or 500000.0),
        )
        return jsonify({"ok": ok, "msg": msg, "user_id": uid}), (200 if ok else 400)

    @app.route("/api/auth/login", methods=["POST"])
    def api_auth_login():
        d = request.json or {}
        rk = f"{request.remote_addr}:{str(d.get('username', '')).strip().lower()}"
        ok, msg, sess = login_user(d.get("username", ""), d.get("password", ""), rate_key=rk)
        if not ok:
            return jsonify({"ok": False, "msg": msg}), 401
        resp = make_response(jsonify({
            "ok": True,
            "msg": msg,
            "csrf_token": sess["csrf_token"],
            "user": sess["user"],
        }))
        resp.set_cookie(
            Config.SESSION_COOKIE_NAME,
            sess["token"],
            httponly=True,
            samesite="Lax",
            secure=Config.SESSION_COOKIE_SECURE,
            max_age=Config.SESSION_TTL_HOURS * 3600,
        )
        return resp

    @app.route("/api/auth/logout", methods=["POST"])
    def api_auth_logout():
        token = request.cookies.get(Config.SESSION_COOKIE_NAME)
        logout_session(token)
        resp = make_response(jsonify({"ok": True, "msg": "Logged out successfully."}))
        resp.delete_cookie(Config.SESSION_COOKIE_NAME)
        return resp

    @app.route("/api/auth/reset/request", methods=["POST"])
    def api_auth_reset_request():
        d = request.json or {}
        ok, msg, token = create_password_reset_token(d.get("username", ""))
        # In local desktop mode, return token directly; in public prod, send via email
        return jsonify({"ok": ok, "msg": msg, "reset_token": token if ok else None})

    @app.route("/api/auth/reset/confirm", methods=["POST"])
    def api_auth_reset_confirm():
        d = request.json or {}
        ok, msg = consume_password_reset_token(d.get("token", ""), d.get("new_password", ""))
        return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)

    @app.route("/api/admin/users")
    def api_admin_users():
        ok, msg, users = admin_list_users(g.user_id)
        return jsonify({"ok": ok, "msg": msg, "users": users}), (200 if ok else 403)

    @app.route("/api/admin/users/<int:target_id>", methods=["POST"])
    def api_admin_update_user(target_id):
        d = request.json or {}
        ok, msg = admin_update_user(
            g.user_id, target_id,
            approval_status=d.get("approval_status"),
            is_active=d.get("is_active"),
            role=d.get("role"),
        )
        return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)

    @app.route("/api/admin/invites", methods=["GET", "POST"])
    def api_admin_invites():
        if request.method == "POST":
            d = request.json or {}
            ok, msg, code = create_invite_code(g.user_id, expires_days=int(d.get("expires_days") or 7))
            return jsonify({"ok": ok, "msg": msg, "code": code}), (200 if ok else 403)
        ok, msg, invites = admin_list_invites(g.user_id)
        return jsonify({"ok": ok, "msg": msg, "invites": invites}), (200 if ok else 403)

    @app.route("/api/admin/audit-logs")
    def api_admin_audit_logs():
        ok, msg, logs = admin_get_audit_logs(g.user_id)
        return jsonify({"ok": ok, "msg": msg, "logs": logs}), (200 if ok else 403)

    # --- PRESERVED v1 API ENDPOINTS (NOW STRICTLY SCOPED BY g.user_id) ---
    @app.route("/api/chart")
    def api_chart():
        symbol = request.args.get("symbol", "RELIANCE.NS").strip().upper()
        tf = request.args.get("tf", "6M")
        data = get_chart_ohlc(symbol, tf)
        if not data:
            return jsonify({"error": f"No data found for {symbol}. Use .NS for NSE or .BO for BSE."}), 404
        return jsonify(data)

    @app.route("/api/charges", methods=["POST"])
    def api_charges():
        d = request.json or {}
        res = calculate_charges(
            d.get("symbol", "RELIANCE.NS"),
            d.get("side", "BUY"),
            d.get("product", "CNC"),
            float(d.get("qty", 0)),
            float(d.get("price", 0)),
        )
        return jsonify(res)

    @app.route("/api/order", methods=["POST"])
    def api_order():
        d = request.json or {}
        symbol = str(d.get("symbol", "")).strip().upper()
        name = d.get("name", symbol)
        side = str(d.get("side", "BUY")).upper()
        product = str(d.get("product", "CNC")).upper()
        order_type = str(d.get("order_type", "MARKET")).upper()
        qty = int(d.get("qty") or 0)
        trigger_price = float(d.get("trigger_price") or 0)
        note = str(d.get("note", "")).strip()
        client_order_id = d.get("client_order_id")

        if qty <= 0:
            return jsonify({"ok": False, "msg": "Quantity must be greater than 0."})

        q = get_quote(symbol)
        if not q or not q.get("price"):
            return jsonify({"ok": False, "msg": f"Could not fetch market price for {symbol}."})
        live_price = q["price"]

        if order_type == "MARKET":
            ok, msg = execute_stock_order_atomic(
                symbol, name, side, product, "MARKET", qty, live_price,
                trigger_price=0.0, note=note, client_order_id=client_order_id, user_id=g.user_id
            )
            return jsonify({"ok": ok, "msg": msg, "data_freshness": q.get("freshness")})

        if trigger_price <= 0:
            return jsonify({"ok": False, "msg": "Enter a valid Limit / Stop-Loss trigger price."})

        should_exec = (
            (order_type == "LIMIT" and side == "BUY" and live_price <= trigger_price) or
            (order_type == "LIMIT" and side == "SELL" and live_price >= trigger_price) or
            (order_type == "SL" and side == "BUY" and live_price >= trigger_price) or
            (order_type == "SL" and side == "SELL" and live_price <= trigger_price)
        )
        if should_exec:
            ok, msg = execute_stock_order_atomic(
                symbol, name, side, product, order_type, qty, live_price,
                trigger_price=trigger_price, note=note, client_order_id=client_order_id, user_id=g.user_id
            )
            return jsonify({"ok": ok, "msg": msg, "data_freshness": q.get("freshness")})

        ok, msg = place_pending_order(
            symbol, name, side, product, order_type, qty, trigger_price,
            note=note, client_order_id=client_order_id, user_id=g.user_id
        )
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/api/cancel_order/<int:oid>", methods=["POST"])
    def api_cancel_order(oid):
        ok, msg = cancel_pending_order(oid, user_id=g.user_id)
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/api/check_orders", methods=["POST"])
    def api_check_orders():
        triggered = check_and_trigger_pending_orders(user_id=g.user_id)
        return jsonify({"triggered": triggered})

    @app.route("/api/mf/search")
    def api_mf_search():
        q = request.args.get("q", "").strip()
        if len(q) < 2:
            return jsonify([])
        try:
            r = requests.get(f"https://api.mfapi.in/mf/search?q={q}", timeout=Config.HTTP_TIMEOUT_SECONDS)
            return jsonify(r.json()[:15])
        except Exception:
            return jsonify([])

    @app.route("/api/mf/nav/<code>")
    def api_mf_nav(code):
        d = get_mf_nav(code)
        if not d:
            return jsonify({"error": f"Could not fetch NAV for scheme {code}."}), 404
        return jsonify(d)

    @app.route("/api/mf/trade", methods=["POST"])
    def api_mf_trade():
        d = request.json or {}
        ok, msg = execute_mf_order_atomic(
            d.get("scheme_code"), d.get("scheme_name", ""), d.get("side", "BUY"),
            float(d.get("amount") or 0), float(d.get("nav") or 0), str(d.get("note", "")).strip(),
            user_id=g.user_id
        )
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/api/portfolio")
    def api_portfolio():
        uid = g.user_id
        conn = get_connection()
        try:
            acc = dict(conn.execute("SELECT * FROM account WHERE user_id=?", (uid,)).fetchone())
            holdings_rows = conn.execute("SELECT * FROM holdings WHERE user_id=?", (uid,)).fetchall()
            positions_rows = conn.execute("SELECT * FROM positions WHERE user_id=?", (uid,)).fetchall()
            mf_rows = conn.execute("SELECT * FROM mf_holdings WHERE user_id=?", (uid,)).fetchall()
            orders_rows = [dict(r) for r in conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 100", (uid,)).fetchall()]
            total_charges_paid = conn.execute("SELECT COALESCE(SUM(charges), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (uid,)).fetchone()[0]
            total_realized_pnl = conn.execute("SELECT COALESCE(SUM(realized_pnl), 0) FROM orders WHERE user_id=? AND status='EXECUTED'", (uid,)).fetchone()[0]
            net_deposits = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM cash_transactions WHERE user_id=? AND tx_type IN ('DEPOSIT', 'WITHDRAWAL')", (uid,)
            ).fetchone()[0]
        finally:
            conn.close()

        holdings, total_eq_curr, stale_warnings = [], 0.0, []
        for h in holdings_rows:
            q = get_quote(h["symbol"])
            ltp = q["price"] if q else h["avg_price"]
            day_pct = q["change_pct"] if q else 0.0
            if not q or q.get("is_stale"):
                stale_warnings.append(h["symbol"])
            inv = h["qty"] * h["avg_price"]
            curr = h["qty"] * ltp
            pnl = curr - inv
            total_eq_curr += curr
            holdings.append({
                "symbol": h["symbol"], "name": h["name"], "qty": h["qty"],
                "avg_price": round(h["avg_price"], 2), "ltp": ltp, "day_pct": day_pct,
                "invested": round(inv, 2), "current": round(curr, 2),
                "pnl": round(pnl, 2), "pnl_pct": round((pnl / inv * 100) if inv else 0, 2),
                "freshness": q.get("freshness") if q else "UNAVAILABLE"
            })

        positions, total_mis_val = [], 0.0
        for p in positions_rows:
            q = get_quote(p["symbol"])
            ltp = q["price"] if q else p["avg_price"]
            locked = abs(p["qty"]) * p["avg_price"]
            pnl = (ltp - p["avg_price"]) * p["qty"]
            total_mis_val += (locked + pnl)
            positions.append({
                "symbol": p["symbol"], "name": p["name"], "qty": p["qty"],
                "side": "LONG" if p["qty"] > 0 else "SHORT",
                "avg_price": round(p["avg_price"], 2), "ltp": ltp,
                "pnl": round(pnl, 2), "pnl_pct": round((pnl / locked * 100) if locked else 0, 2),
                "freshness": q.get("freshness") if q else "UNAVAILABLE"
            })

        mfs, total_mf_curr = [], 0.0
        for m in mf_rows:
            nav_data = get_mf_nav(m["scheme_code"])
            nav = nav_data["nav"] if nav_data else m["avg_nav"]
            inv = m["units"] * m["avg_nav"]
            curr = m["units"] * nav
            pnl = curr - inv
            total_mf_curr += curr
            mfs.append({
                "scheme_code": m["scheme_code"], "scheme_name": m["scheme_name"],
                "units": round(m["units"], 4), "avg_nav": round(m["avg_nav"], 2),
                "nav": round(nav, 2), "invested": round(inv, 2), "current": round(curr, 2),
                "pnl": round(pnl, 2), "pnl_pct": round((pnl / inv * 100) if inv else 0, 2),
                "freshness": nav_data.get("freshness") if nav_data else "UNAVAILABLE"
            })

        net_worth = round(acc["cash"] + total_eq_curr + total_mis_val + total_mf_curr, 2)
        capital_base = net_deposits if net_deposits > 0 else acc["initial_capital"]
        port_ret_pct = round(((net_worth - capital_base) / capital_base) * 100, 2) if capital_base else 0.0

        nifty_q = get_quote("^NSEI")
        nifty_now = nifty_q["price"] if nifty_q else None
        nifty_start = acc["nifty_start_price"] or 24000.0
        nifty_ret_pct = round(((nifty_now - nifty_start) / nifty_start) * 100, 2) if nifty_now else 0.0
        alpha = round(port_ret_pct - nifty_ret_pct, 2)

        return jsonify({
            "account": acc,
            "net_worth": net_worth,
            "net_external_capital": round(capital_base, 2),
            "portfolio_return_pct": port_ret_pct,
            "nifty_return_pct": nifty_ret_pct,
            "benchmark_meta": {"symbol": "^NSEI", "type": "Price Index (not TRI)", "source": "yfinance (delayed/indicative)"},
            "alpha": alpha,
            "total_charges_paid": round(total_charges_paid, 2),
            "total_realized_pnl": round(total_realized_pnl, 2),
            "stale_warnings": stale_warnings,
            "holdings": holdings,
            "positions": positions,
            "mfs": mfs,
            "orders": orders_rows,
            "popular": POPULAR_STOCKS
        })

    @app.route("/api/account/funds", methods=["POST"])
    def api_funds():
        d = request.json or {}
        ok, msg = manage_virtual_funds(d.get("action"), d.get("amount", 0), user_id=g.user_id)
        return jsonify({"ok": ok, "msg": msg})

    # --- SYSTEM, LEDGER & FEES ---
    @app.route("/api/system/health")
    def api_system_health():
        return jsonify({"ok": True, "providers": get_provider_health(), "phase": "Ultimate-Release"})

    @app.route("/api/system/backup", methods=["POST"])
    def api_system_backup():
        if g.user_role != "admin":
            return jsonify({"ok": False, "error": "Admin privileges required for database backup."}), 403
        path = create_database_backup(tag="manual")
        return jsonify({"ok": bool(path), "backup_path": path})


    @app.route("/api/system/backups")
    def api_system_backups():
        if g.user_role != "admin":
            return jsonify({"ok": False, "error": "Admin privileges required."}), 403
        return jsonify({"ok": True, "backups": list_database_backups()})

    @app.route("/api/system/restore", methods=["POST"])
    def api_system_restore():
        if g.user_role != "admin":
            return jsonify({"ok": False, "error": "Admin privileges required."}), 403
        d = request.json or {}
        if not d.get("confirm"):
            return jsonify({"ok": False, "msg": "Explicit confirmation is required before restoring a database."}), 400
        ok, msg, safety = restore_database_backup(str(d.get("filename", "")))
        return jsonify({"ok": ok, "msg": msg, "safety_backup": safety}), (200 if ok else 400)

    @app.route("/api/ledger/cash")
    def api_cash_ledger():
        conn = get_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM cash_transactions WHERE user_id=? ORDER BY id DESC LIMIT 200", (g.user_id,)).fetchall()]
            return jsonify(rows)
        finally:
            conn.close()

    @app.route("/api/fees")
    def api_fees():
        return jsonify(list_fee_schedules())

    # --- PHASE 2: PORTFOLIO & DASHBOARD ---
    @app.route("/api/dashboard/summary")
    def api_dashboard_summary():
        bench = request.args.get("benchmark", "^NSEI")
        date_range = request.args.get("range", "ALL")
        return jsonify(get_dashboard_summary(benchmark_symbol=bench, date_range=date_range, user_id=g.user_id))

    @app.route("/api/dividends", methods=["GET", "POST"])
    def api_dividends():
        if request.method == "POST":
            d = request.json or {}
            ok, msg = record_dividend(
                d.get("symbol", ""),
                d.get("ex_date", ""),
                float(d.get("amount_per_share") or 0),
                float(d.get("qty") or 0),
                user_id=g.user_id,
            )
            return jsonify({"ok": ok, "msg": msg})
        conn = get_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM dividends WHERE user_id=? ORDER BY id DESC LIMIT 100", (g.user_id,)).fetchall()]
            return jsonify(rows)
        finally:
            conn.close()

    # --- PHASE 3: MUTUAL FUND RESEARCH ---
    @app.route("/api/mf/research/<code>")
    def api_mf_research(code):
        data = get_mf_full_history(code)
        if not data:
            return jsonify({"ok": False, "error": f"Could not fetch historical NAVs for {code}."}), 404
        analytics = compute_mf_analytics(data["history"])
        hist = data["history"]
        step = max(1, len(hist) // 300)
        sampled = hist[::step]
        if sampled and sampled[-1] != hist[-1]:
            sampled.append(hist[-1])
        return jsonify({
            "ok": True,
            "meta": {k: v for k, v in data.items() if k != "history"},
            "analytics": analytics,
            "history": sampled,
        })

    @app.route("/api/mf/compare", methods=["POST"])
    def api_mf_compare():
        d = request.json or {}
        codes = d.get("scheme_codes", [])
        return jsonify(compare_mutual_funds(codes))

    @app.route("/api/mf/sip/historical", methods=["POST"])
    def api_mf_sip_historical():
        d = request.json or {}
        code = str(d.get("scheme_code", "")).strip()
        monthly_amt = float(d.get("monthly_amount") or 5000)
        years = int(d.get("years") or 3)
        data = get_mf_full_history(code)
        if not data:
            return jsonify({"ok": False, "msg": "Could not load scheme NAV history."}), 404
        res = simulate_historical_sip(data["history"], monthly_amt, years)
        res["scheme_name"] = data["scheme_name"]
        return jsonify(res)

    @app.route("/api/mf/calculator/projection", methods=["POST"])
    def api_mf_projection():
        d = request.json or {}
        return jsonify(calculate_hypothetical_projection(
            d.get("mode", "SIP"),
            float(d.get("amount") or 5000),
            float(d.get("expected_return_pct") or 12.0),
            int(d.get("years") or 5),
        ))

    # --- PHASE 4: STOCK SCREENER ---
    @app.route("/api/screener/prebuilt")
    def api_screener_prebuilt():
        return jsonify({"prebuilt": PREBUILT_SCREENS, "saved": list_saved_screens(user_id=g.user_id)})

    @app.route("/api/screener/run", methods=["POST"])
    def api_screener_run():
        d = request.json or {}
        res = run_screener(
            rules=d.get("rules", []),
            logic=d.get("logic", "AND"),
            search=d.get("search", ""),
            sort_by=d.get("sort_by", "market_cap_cr"),
            sort_dir=d.get("sort_dir", "desc"),
            page=int(d.get("page") or 1),
            page_size=int(d.get("page_size") or 10),
            symbols=d.get("symbols"),
            force_refresh=bool(d.get("force_refresh", False)),
        )
        return jsonify(res)

    @app.route("/api/screener/saved", methods=["GET", "POST"])
    def api_screener_saved():
        if request.method == "POST":
            d = request.json or {}
            ok, msg = save_custom_screen(d.get("name", ""), d.get("logic", "AND"), d.get("rules", []), user_id=g.user_id)
            return jsonify({"ok": ok, "msg": msg, "saved": list_saved_screens(user_id=g.user_id)})
        return jsonify(list_saved_screens(user_id=g.user_id))

    @app.route("/api/screener/saved/<int:sid>", methods=["DELETE", "POST"])
    def api_screener_saved_delete(sid):
        ok, msg = delete_saved_screen(sid, user_id=g.user_id)
        return jsonify({"ok": ok, "msg": msg, "saved": list_saved_screens(user_id=g.user_id)})

    # --- PHASE 5: BACKTESTING LAB ---
    @app.route("/api/backtest/strategies")
    def api_backtest_strategies():
        return jsonify({"strategies": STRATEGIES, "runs": list_backtest_runs(user_id=g.user_id)})

    @app.route("/api/backtest/run", methods=["POST"])
    def api_backtest_run():
        d = request.json or {}
        res = run_backtest(
            symbol=str(d.get("symbol", "RELIANCE.NS")),
            strategy_key=str(d.get("strategy_key", "sma_crossover")),
            start_date=d.get("start_date"),
            end_date=d.get("end_date"),
            interval=str(d.get("interval", "1d")),
            initial_capital=float(d.get("initial_capital") or 100000.0),
            position_size_pct=float(d.get("position_size_pct") or 95.0),
            stop_loss_pct=float(d.get("stop_loss_pct") or 0.0),
            target_pct=float(d.get("target_pct") or 0.0),
            trailing_stop_pct=float(d.get("trailing_stop_pct") or 0.0),
            slippage_bps=float(d.get("slippage_bps") if d.get("slippage_bps") is not None else 10.0),
            include_charges=bool(d.get("include_charges", True)),
            strategy_params=d.get("strategy_params") or {},
            save_run=bool(d.get("save_run", True)),
            user_id=g.user_id,
        )
        return jsonify(res)

    @app.route("/api/backtest/runs")
    def api_backtest_runs():
        return jsonify(list_backtest_runs(user_id=g.user_id))

    @app.route("/api/backtest/runs/<int:run_id>", methods=["GET", "DELETE"])
    def api_backtest_run_detail(run_id):
        if request.method == "DELETE":
            ok, msg = delete_backtest_run(run_id, user_id=g.user_id)
            return jsonify({"ok": ok, "msg": msg})
        detail = get_backtest_run_detail(run_id, user_id=g.user_id)
        if not detail:
            return jsonify({"ok": False, "error": "Backtest run not found."}), 404
        return jsonify({"ok": True, "run": detail})

    # --- PHASE 6: LEARNING ACADEMY & INDIAN TAX CENTRE ---
    @app.route("/api/learning/overview")
    def api_learning_overview():
        return jsonify(get_learning_overview(user_id=g.user_id))

    @app.route("/api/learning/complete", methods=["POST"])
    def api_learning_complete():
        d = request.json or {}
        ok, msg = mark_lesson_complete(str(d.get("lesson_id", "")), user_id=g.user_id)
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/api/learning/quiz/submit", methods=["POST"])
    def api_learning_quiz_submit():
        d = request.json or {}
        return jsonify(submit_quiz(str(d.get("quiz_id", "")), d.get("answers", []), user_id=g.user_id))

    @app.route("/api/tax/rules")
    def api_tax_rules():
        return jsonify(list_tax_rules())

    @app.route("/api/tax/estimate")
    def api_tax_estimate():
        fy = request.args.get("fy", "2026-27")
        return jsonify(estimate_indian_taxes(fy=fy, user_id=g.user_id))

    @app.route("/api/tax/report/save", methods=["POST"])
    def api_tax_report_save():
        d = request.json or {}
        ok, msg = save_tax_report(str(d.get("fy", "2026-27")), user_id=g.user_id)
        return jsonify({"ok": ok, "msg": msg})


    # --- ULTIMATE RELEASE UPGRADE ENDPOINTS ---
    @app.route("/api/search/stocks")
    def api_search_stocks():
        q = request.args.get("q", "").strip()
        return jsonify(search_indian_stocks(q, limit=12))

    @app.route("/api/portfolio/asset-chart")
    def api_portfolio_asset_chart():
        atype = request.args.get("type", "STOCK").upper()
        ident = request.args.get("id", "").strip()
        if not ident:
            return jsonify({"ok": False, "error": "Missing asset identifier."}), 400
        return jsonify(get_asset_purchase_chart(atype, ident, user_id=g.user_id))

    @app.route("/api/mf/brief/<code>")
    def api_mf_brief(code):
        return jsonify(get_mf_curated_brief(code))

    @app.route("/api/mf/screener", methods=["POST"])
    def api_mf_screener():
        d = request.json or {}
        return jsonify(run_mf_screener(
            category=d.get("category", "ALL"),
            risk=d.get("risk", "ALL"),
            max_expense=d.get("max_expense"),
            min_cagr_3y=d.get("min_cagr_3y"),
            search=d.get("search", ""),
        ))

    @app.route("/api/mf/calculator/stepup-sip", methods=["POST"])
    def api_mf_stepup_sip():
        d = request.json or {}
        return jsonify(calculate_stepup_sip(
            float(d.get("monthly_amount") or 5000),
            float(d.get("stepup_pct") or 10),
            float(d.get("expected_return_pct") or 12),
            int(d.get("years") or 10),
        ))

    @app.route("/api/screener/peers/<symbol>")
    def api_screener_peers(symbol):
        return jsonify(get_stock_peer_comparison(symbol))

    @app.route("/api/tax/mark-paid", methods=["POST"])
    def api_tax_mark_paid():
        d = request.json or {}
        ok, msg = mark_tax_paid(
            str(d.get("fy", "2026-27")),
            float(d.get("amount") or 0),
            challan_note=str(d.get("note", "")),
            user_id=g.user_id,
        )
        return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)

    @app.route("/api/export/<report_type>")
    def api_export_report(report_type):
        fmt = request.args.get("fmt", "csv").lower()
        side = request.args.get("side", "ALL").upper()
        fy = request.args.get("fy", "2026-27")
        data_bytes, mime, filename = generate_export_bytes(
            report_type, fmt=fmt, user_id=g.user_id, side_filter=side, fy=fy
        )
        return Response(
            data_bytes,
            mimetype=mime,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.route("/api/news")
    def api_news():
        sym = request.args.get("symbol", "RELIANCE.NS").strip().upper()
        name = request.args.get("name", "").strip()
        return jsonify(get_stock_news_and_events(sym, company_name=name or None))

    @app.route("/api/chat", methods=["POST"])
    def api_chat():
        d = request.json or {}
        reply = answer_chatbot_query(str(d.get("message", "")), user_id=g.user_id)
        return jsonify({"ok": True, "reply": reply})


    # --- FINPULSE PHASE 6 UNIFIED ENDPOINTS ---
    @app.route("/api/finpulse/calculator", methods=["POST"])
    def api_finpulse_calculator():
        d = request.json or {}
        return jsonify(calculate_finpulse_projection(
            mode=d.get("mode", "SIP"),
            amount=float(d.get("amount") or 10000),
            expected_return=float(d.get("expected_return") or 12.0),
            years=int(d.get("years") or 10),
            inflation=float(d.get("inflation") or 6.0),
            tax_rule=d.get("tax_rule", "LTCG_12_5"),
        ))

    @app.route("/api/finpulse/mom/sample")
    def api_finpulse_mom_sample():
        return jsonify({"ok": True, **SAMPLE_MOM_DISCLOSURES})

    @app.route("/api/finpulse/mom/compare", methods=["POST"])
    def api_finpulse_mom_compare():
        d = request.json or {}
        return jsonify(compare_mom_csv_text(d.get("prev_csv", ""), d.get("curr_csv", "")))

    @app.route("/api/cron/check-orders")
    def api_cron_check_orders():
        triggered = check_and_trigger_pending_orders()
        return jsonify({"ok": True, "triggered_count": len(triggered), "triggered": triggered})

    return app

app = create_app()

if __name__ == "__main__":
    run_migrations()
    start_pending_order_worker()
    print(f"TradeSim India (Ultimate Release) running at http://{Config.HOST}:{Config.PORT}")
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG)

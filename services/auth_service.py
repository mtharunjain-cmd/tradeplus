import os
import re
import hmac
import json
import time
import hashlib
import secrets
import datetime
from config import Config
from database.connection import get_connection, db_transaction, utc_now_iso

PBKDF2_ITERATIONS = 310000
_LOGIN_ATTEMPTS = {}  # key -> list of epoch timestamps

def hash_password(password):
    """Hash a password using PBKDF2-HMAC-SHA256 with a 16-byte random salt."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${dk.hex()}"

def verify_password(password, stored_hash):
    """Constant-time verification of a password against stored PBKDF2 hash."""
    if not password or not stored_hash or "$" not in stored_hash:
        return False
    try:
        algo, iter_str, salt, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iter_str))
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False

def _check_rate_limit(key):
    now = time.time()
    window = Config.LOGIN_RATE_LIMIT_WINDOW_SEC
    attempts = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < window]
    _LOGIN_ATTEMPTS[key] = attempts
    return len(attempts) < Config.LOGIN_RATE_LIMIT_MAX

def _record_failed_attempt(key):
    _LOGIN_ATTEMPTS.setdefault(key, []).append(time.time())

def clear_rate_limits():
    _LOGIN_ATTEMPTS.clear()

def _log_auth_audit(conn, user_id, action, details):
    conn.execute(
        "INSERT INTO audit_logs (user_id, timestamp, action, details) VALUES (?, ?, ?, ?)",
        (user_id or 1, utc_now_iso(), action, json.dumps(details) if isinstance(details, dict) else str(details)),
    )

def _validate_username(username):
    u = (username or "").strip().lower()
    if not re.match(r"^[a-z0-9_.-]{3,32}$", u):
        return None
    return u

def is_owner_password_set(db_path=None):
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT password_hash FROM users WHERE id=1").fetchone()
        return bool(row and row["password_hash"])
    finally:
        conn.close()

def is_auth_enforced(db_path=None):
    """Auth is enforced when TRADESIM_REQUIRE_AUTH=true OR once the owner sets a password."""
    return Config.REQUIRE_AUTH or is_owner_password_set(db_path=db_path)

def set_owner_password(new_password, db_path=None):
    """Enable multi-user password security for the initial local owner (user_id=1)."""
    try:
        pw_hash = hash_password(new_password)
    except ValueError as e:
        return False, str(e)
    with db_transaction(db_path) as conn:
        conn.execute("UPDATE users SET password_hash=?, role='admin', approval_status='APPROVED', is_active=1 WHERE id=1", (pw_hash,))
        _log_auth_audit(conn, 1, "OWNER_PASSWORD_SET", {"username": "owner"})
    return True, "Owner admin password set! Multi-user authentication is now active."

def create_invite_code(admin_user_id=1, expires_days=7, db_path=None):
    conn = get_connection(db_path)
    try:
        u = conn.execute("SELECT role FROM users WHERE id=?", (admin_user_id,)).fetchone()
        if not u or u["role"] != "admin":
            return False, "Admin privileges required.", None
    finally:
        conn.close()

    code = "TS-" + secrets.token_hex(4).upper()
    now = utc_now_iso()
    exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=int(expires_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO invite_codes (code, created_by, is_used, created_at, expires_at) VALUES (?, ?, 0, ?, ?)",
            (code, admin_user_id, now, exp),
        )
        _log_auth_audit(conn, admin_user_id, "INVITE_CREATED", {"code": code})
    return True, f"Invite code {code} created.", code

def register_user(username, email, password, invite_code=None, starting_capital=500000.0, db_path=None):
    """
    Register a new user with secure PBKDF2 hashing and isolated virtual account provisioning.
    Users with a valid invite code are auto-approved; otherwise status is PENDING admin approval.
    """
    u = _validate_username(username)
    if not u:
        return False, "Username must be 3-32 characters (letters, numbers, _, ., -).", None
    email_clean = (email or "").strip().lower()
    if email_clean and "@" not in email_clean:
        return False, "Enter a valid email address.", None

    try:
        pw_hash = hash_password(password)
    except ValueError as e:
        return False, str(e), None

    now = utc_now_iso()
    with db_transaction(db_path) as conn:
        exists = conn.execute("SELECT id FROM users WHERE username=? OR (email IS NOT NULL AND email=?)", (u, email_clean or None)).fetchone()
        if exists:
            return False, "Username or email is already registered.", None

        approval_status = "PENDING"
        used_code = None
        if invite_code and invite_code.strip():
            ic = conn.execute("SELECT * FROM invite_codes WHERE code=? AND is_used=0", (invite_code.strip().upper(),)).fetchone()
            if not ic:
                return False, "Invalid or already used invite code.", None
            if ic["expires_at"] and ic["expires_at"] < now:
                return False, "Invite code has expired.", None
            approval_status = "APPROVED"
            used_code = ic["code"]

        cur = conn.execute(
            """INSERT INTO users (username, email, password_hash, role, is_active, approval_status, created_at)
               VALUES (?, ?, ?, 'user', 1, ?, ?)""",
            (u, email_clean or None, pw_hash, approval_status, now),
        )
        new_uid = cur.lastrowid

        if used_code:
            conn.execute("UPDATE invite_codes SET is_used=1, used_by=? WHERE code=?", (new_uid, used_code))

        # Provision isolated virtual trading account & initial deposit ledger entry
        cap = float(starting_capital or 500000.0)
        conn.execute(
            "INSERT INTO account (user_id, cash, initial_capital, created_at, nifty_start_price) VALUES (?, ?, ?, ?, 24000.0)",
            (new_uid, cap, cap, now),
        )
        conn.execute(
            "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (?, ?, 'DEPOSIT', ?, ?, 'Initial Virtual Capital')",
            (new_uid, now, cap, cap),
        )
        _log_auth_audit(conn, new_uid, "USER_REGISTERED", {"username": u, "approval_status": approval_status, "invite": bool(used_code)})

    msg = "Registration successful! You can now log in." if approval_status == "APPROVED" else "Registration submitted! Waiting for admin approval."
    return True, msg, new_uid

def login_user(username, password, rate_key=None, db_path=None):
    u = (username or "").strip().lower()
    rk = rate_key or u
    if not _check_rate_limit(rk):
        return False, "Too many failed login attempts. Please try again later.", None

    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
    finally:
        conn.close()

    if not row or not verify_password(password, row["password_hash"]):
        _record_failed_attempt(rk)
        return False, "Invalid username or password.", None

    if not row["is_active"]:
        return False, "Account is disabled. Contact an administrator.", None
    if row["approval_status"] != "APPROVED":
        return False, "Account is pending admin approval.", None

    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_iso = (now_dt + datetime.timedelta(hours=Config.SESSION_TTL_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO user_sessions (token, user_id, csrf_token, created_at, expires_at, is_revoked) VALUES (?, ?, ?, ?, ?, 0)",
            (token, row["id"], csrf_token, now_iso, exp_iso),
        )
        _log_auth_audit(conn, row["id"], "USER_LOGIN", {"username": u})

    session_data = {
        "token": token,
        "csrf_token": csrf_token,
        "expires_at": exp_iso,
        "user": {"id": row["id"], "username": row["username"], "email": row["email"], "role": row["role"]},
    }
    return True, "Login successful.", session_data

def validate_session(token, db_path=None):
    if not token:
        return None
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """SELECT s.token, s.user_id, s.csrf_token, s.expires_at, s.is_revoked,
                      u.username, u.email, u.role, u.is_active, u.approval_status
               FROM user_sessions s
               JOIN users u ON u.id = s.user_id
               WHERE s.token=?""",
            (token,),
        ).fetchone()
        if not row:
            return None
        if row["is_revoked"] or not row["is_active"] or row["approval_status"] != "APPROVED":
            return None
        if row["expires_at"] <= utc_now_iso():
            return None
        return {
            "token": row["token"],
            "user_id": row["user_id"],
            "csrf_token": row["csrf_token"],
            "expires_at": row["expires_at"],
            "username": row["username"],
            "email": row["email"],
            "role": row["role"],
        }
    finally:
        conn.close()

def logout_session(token, db_path=None):
    if not token:
        return True
    with db_transaction(db_path) as conn:
        row = conn.execute("SELECT user_id FROM user_sessions WHERE token=?", (token,)).fetchone()
        conn.execute("UPDATE user_sessions SET is_revoked=1 WHERE token=?", (token,))
        if row:
            _log_auth_audit(conn, row["user_id"], "USER_LOGOUT", {})
    return True

def verify_csrf(session_info, provided_token):
    if not session_info or not provided_token:
        return False
    return hmac.compare_digest(str(session_info["csrf_token"]), str(provided_token))

def create_password_reset_token(username, db_path=None):
    u = (username or "").strip().lower()
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT id FROM users WHERE username=?", (u,)).fetchone()
    finally:
        conn.close()
    if not row:
        return False, "User not found.", None

    token = secrets.token_urlsafe(24)
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    exp_iso = (now_dt + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db_transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO password_reset_tokens (token, user_id, created_at, expires_at, is_used) VALUES (?, ?, ?, ?, 0)",
            (token, row["id"], now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), exp_iso),
        )
        _log_auth_audit(conn, row["id"], "PASSWORD_RESET_REQUESTED", {"username": u})
    return True, "Password reset token generated (valid for 1 hour).", token

def consume_password_reset_token(token, new_password, db_path=None):
    try:
        pw_hash = hash_password(new_password)
    except ValueError as e:
        return False, str(e)

    now_iso = utc_now_iso()
    with db_transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM password_reset_tokens WHERE token=? AND is_used=0", (token,)).fetchone()
        if not row or row["expires_at"] <= now_iso:
            return False, "Invalid or expired password reset token."
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (pw_hash, row["user_id"]))
        conn.execute("UPDATE password_reset_tokens SET is_used=1 WHERE token=?", (token,))
        # Revoke all active sessions on password reset
        conn.execute("UPDATE user_sessions SET is_revoked=1 WHERE user_id=?", (row["user_id"],))
        _log_auth_audit(conn, row["user_id"], "PASSWORD_RESET_COMPLETED", {})
    return True, "Password updated successfully. Please log in with your new password."

# --- ADMIN FUNCTIONS ---
def _require_admin(admin_user_id, db_path=None):
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT role, is_active FROM users WHERE id=?", (admin_user_id,)).fetchone()
        return bool(row and row["role"] == "admin" and row["is_active"])
    finally:
        conn.close()

def admin_list_users(admin_user_id, db_path=None):
    if not _require_admin(admin_user_id, db_path=db_path):
        return False, "Forbidden: Admin privileges required.", []
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """SELECT u.id, u.username, u.email, u.role, u.is_active, u.approval_status, u.created_at,
                      COALESCE(a.cash, 0) AS cash
               FROM users u LEFT JOIN account a ON a.user_id = u.id
               ORDER BY u.id ASC"""
        ).fetchall()
        return True, "OK", [dict(r) for r in rows]
    finally:
        conn.close()

def admin_update_user(admin_user_id, target_user_id, approval_status=None, is_active=None, role=None, db_path=None):
    if not _require_admin(admin_user_id, db_path=db_path):
        return False, "Forbidden: Admin privileges required."
    if int(target_user_id) == 1 and (is_active == 0 or role == "user"):
        return False, "Cannot disable or demote the primary owner account."

    with db_transaction(db_path) as conn:
        if approval_status in ("APPROVED", "PENDING", "REJECTED"):
            conn.execute("UPDATE users SET approval_status=? WHERE id=?", (approval_status, target_user_id))
        if is_active in (0, 1, True, False):
            conn.execute("UPDATE users SET is_active=? WHERE id=?", (1 if is_active else 0, target_user_id))
            if not is_active:
                conn.execute("UPDATE user_sessions SET is_revoked=1 WHERE user_id=?", (target_user_id,))
        if role in ("user", "admin"):
            conn.execute("UPDATE users SET role=? WHERE id=?", (role, target_user_id))
        _log_auth_audit(conn, admin_user_id, "ADMIN_USER_UPDATED", {"target_user_id": target_user_id, "approval_status": approval_status, "is_active": is_active, "role": role})
    return True, "User updated."

def admin_list_invites(admin_user_id, db_path=None):
    if not _require_admin(admin_user_id, db_path=db_path):
        return False, "Forbidden: Admin privileges required.", []
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM invite_codes ORDER BY created_at DESC LIMIT 50").fetchall()
        return True, "OK", [dict(r) for r in rows]
    finally:
        conn.close()

def admin_get_audit_logs(admin_user_id, limit=100, db_path=None):
    if not _require_admin(admin_user_id, db_path=db_path):
        return False, "Forbidden: Admin privileges required.", []
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """SELECT a.id, a.user_id, u.username, a.timestamp, a.action, a.details
               FROM audit_logs a LEFT JOIN users u ON u.id = a.user_id
               ORDER BY a.id DESC LIMIT ?""",
            (int(limit),),
        ).fetchall()
        return True, "OK", [dict(r) for r in rows]
    finally:
        conn.close()

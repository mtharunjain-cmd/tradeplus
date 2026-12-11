import os
import shutil
import datetime
from config import Config
from database.connection import get_connection, utc_now_iso

def create_database_backup(db_path=None, tag="manual"):
    path = db_path or Config.DB_PATH
    if not os.path.exists(path):
        return None
    os.makedirs(Config.BACKUP_DIR, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_name = f"trade_sim_{tag}_{ts}.db"
    backup_path = os.path.join(Config.BACKUP_DIR, backup_name)
    shutil.copy2(path, backup_path)
    return backup_path

def _migration_001_v1_baseline(conn):
    """Preserve all v1 baseline tables if starting from a fresh database."""
    conn.execute("""CREATE TABLE IF NOT EXISTS account (
        id INTEGER PRIMARY KEY,
        cash REAL,
        initial_capital REAL,
        created_at TEXT,
        nifty_start_price REAL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS holdings (
        symbol TEXT PRIMARY KEY,
        name TEXT,
        qty INTEGER,
        avg_price REAL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS positions (
        symbol TEXT PRIMARY KEY,
        name TEXT,
        qty INTEGER,
        avg_price REAL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS mf_holdings (
        scheme_code TEXT PRIMARY KEY,
        scheme_name TEXT,
        units REAL,
        avg_nav REAL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        asset_type TEXT,
        symbol TEXT,
        name TEXT,
        side TEXT,
        product TEXT,
        order_type TEXT,
        qty REAL,
        price REAL,
        trigger_price REAL,
        charges REAL,
        charge_breakdown TEXT,
        realized_pnl REAL,
        status TEXT,
        note TEXT
    )""")

def _migration_002_phase1_foundation(conn):
    """Add Phase 1 foundation tables without touching or deleting existing v1 data."""
    now = utc_now_iso()

    # Users (default owner id=1 for local single-user continuity)
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        email TEXT UNIQUE,
        password_hash TEXT,
        role TEXT NOT NULL DEFAULT 'owner',
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )""")
    conn.execute(
        "INSERT OR IGNORE INTO users (id, username, email, role, is_active, created_at) VALUES (1, 'owner', 'owner@local', 'admin', 1, ?)",
        (now,),
    )

    # Cash-flow ledger (separates deposits/withdrawals from trading P&L)
    conn.execute("""CREATE TABLE IF NOT EXISTS cash_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        timestamp TEXT NOT NULL,
        tx_type TEXT NOT NULL,
        amount REAL NOT NULL,
        balance_after REAL NOT NULL,
        reference_order_id INTEGER,
        note TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    # Stock & MF detailed transaction ledgers
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        order_id INTEGER,
        timestamp TEXT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        product TEXT NOT NULL,
        qty INTEGER NOT NULL,
        price REAL NOT NULL,
        charges REAL NOT NULL DEFAULT 0.0,
        realized_pnl REAL NOT NULL DEFAULT 0.0,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    conn.execute("""CREATE TABLE IF NOT EXISTS mutual_fund_transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        order_id INTEGER,
        timestamp TEXT NOT NULL,
        scheme_code TEXT NOT NULL,
        scheme_name TEXT NOT NULL,
        side TEXT NOT NULL,
        units REAL NOT NULL,
        nav REAL NOT NULL,
        amount REAL NOT NULL,
        charges REAL NOT NULL DEFAULT 0.0,
        realized_pnl REAL NOT NULL DEFAULT 0.0,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    conn.execute("""CREATE TABLE IF NOT EXISTS dividends (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        symbol TEXT NOT NULL,
        ex_date TEXT NOT NULL,
        amount_per_share REAL NOT NULL,
        qty REAL NOT NULL,
        total_amount REAL NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    # Market Data Cache
    conn.execute("""CREATE TABLE IF NOT EXISTS market_data_cache (
        cache_key TEXT PRIMARY KEY,
        data_type TEXT NOT NULL,
        symbol TEXT NOT NULL,
        payload TEXT NOT NULL,
        source TEXT NOT NULL,
        data_timestamp TEXT,
        retrieved_at TEXT NOT NULL
    )""")

    # Configurable Fee Schedule (seeded with Groww equity & MF schedule)
    conn.execute("""CREATE TABLE IF NOT EXISTS fee_schedule (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        broker_name TEXT NOT NULL,
        product TEXT NOT NULL,
        exchange TEXT NOT NULL,
        brokerage_pct REAL NOT NULL,
        brokerage_min REAL NOT NULL,
        brokerage_max REAL NOT NULL,
        brokerage_sebi_cap_pct REAL NOT NULL,
        stt_buy_pct REAL NOT NULL,
        stt_sell_pct REAL NOT NULL,
        exchange_txn_pct REAL NOT NULL,
        sebi_pct REAL NOT NULL,
        ipft_pct REAL NOT NULL,
        stamp_buy_pct REAL NOT NULL,
        dp_sell_flat REAL NOT NULL,
        dp_sell_low_val_flat REAL NOT NULL,
        dp_low_val_threshold REAL NOT NULL,
        gst_pct REAL NOT NULL,
        effective_from TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        UNIQUE(broker_name, product, exchange, effective_from)
    )""")

    fee_rows = [
        ("Groww", "CNC", "NSE", 0.001, 5.0, 20.0, 0.025, 0.001, 0.001, 0.0000307, 0.000001, 0.000001, 0.00015, 20.0, 3.5, 100.0, 0.18, "2024-10-01"),
        ("Groww", "CNC", "BSE", 0.001, 5.0, 20.0, 0.025, 0.001, 0.001, 0.0000375, 0.000001, 0.0,      0.00015, 20.0, 3.5, 100.0, 0.18, "2024-10-01"),
        ("Groww", "MIS", "NSE", 0.001, 5.0, 20.0, 0.025, 0.0,   0.00025, 0.0000307, 0.000001, 0.000001, 0.00003, 0.0,  0.0, 0.0,   0.18, "2024-10-01"),
        ("Groww", "MIS", "BSE", 0.001, 5.0, 20.0, 0.025, 0.0,   0.00025, 0.0000375, 0.000001, 0.0,      0.00003, 0.0,  0.0, 0.0,   0.18, "2024-10-01"),
        ("Groww", "MF",  "ALL", 0.0,   0.0, 0.0,  0.0,   0.0,   0.0,     0.0,       0.0,      0.0,      0.00005, 0.0,  0.0, 0.0,   0.0,  "2024-10-01"),
    ]
    conn.executemany("""INSERT OR IGNORE INTO fee_schedule (
        broker_name, product, exchange, brokerage_pct, brokerage_min, brokerage_max,
        brokerage_sebi_cap_pct, stt_buy_pct, stt_sell_pct, exchange_txn_pct, sebi_pct,
        ipft_pct, stamp_buy_pct, dp_sell_flat, dp_sell_low_val_flat, dp_low_val_threshold,
        gst_pct, effective_from
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", fee_rows)

    # Audit logs
    conn.execute("""CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        timestamp TEXT NOT NULL,
        action TEXT NOT NULL,
        details TEXT
    )""")

    # Future-phase schema placeholders (ready for Phases 2-7)
    conn.execute("""CREATE TABLE IF NOT EXISTS watchlists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS watchlist_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        watchlist_id INTEGER NOT NULL,
        symbol TEXT NOT NULL,
        added_at TEXT NOT NULL,
        FOREIGN KEY (watchlist_id) REFERENCES watchlists(id) ON DELETE CASCADE
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS saved_screens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        criteria_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS backtest_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        symbol TEXT NOT NULL,
        strategy TEXT NOT NULL,
        params_json TEXT NOT NULL,
        metrics_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tax_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        financial_year TEXT NOT NULL,
        report_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")

    # Add idempotency column to orders if not present
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
    if "client_order_id" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN client_order_id TEXT")

    # Indexes for performance
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_client_id ON orders(client_order_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cash_tx_user_ts ON cash_transactions(user_id, timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stock_tx_user_ts ON stock_transactions(user_id, timestamp)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mf_tx_user_ts ON mutual_fund_transactions(user_id, timestamp)")

    # Seed initial account & initial deposit ledger entry if empty
    acc = conn.execute("SELECT * FROM account WHERE id=1").fetchone()
    if not acc:
        conn.execute(
            "INSERT INTO account (id, cash, initial_capital, created_at, nifty_start_price) VALUES (1, 500000.0, 500000.0, ?, 24000.0)",
            (now,),
        )
        conn.execute(
            "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (1, ?, 'DEPOSIT', 500000.0, 500000.0, 'Initial Virtual Capital')",
            (now,),
        )
    else:
        # Backfill initial deposit ledger if upgrading an existing v1 DB
        has_tx = conn.execute("SELECT COUNT(*) FROM cash_transactions").fetchone()[0]
        if has_tx == 0:
            conn.execute(
                "INSERT INTO cash_transactions (user_id, timestamp, tx_type, amount, balance_after, note) VALUES (1, ?, 'DEPOSIT', ?, ?, 'Migrated v1 Initial Capital')",
                (acc["created_at"] or now, acc["initial_capital"], acc["cash"]),
            )


def _migration_003_phase5_backtest_trades(conn):
    """Add backtest_trades and strategy_definitions tables for reproducible backtesting."""
    conn.execute("""CREATE TABLE IF NOT EXISTS backtest_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER NOT NULL,
        entry_date TEXT NOT NULL,
        exit_date TEXT NOT NULL,
        entry_price REAL NOT NULL,
        exit_price REAL NOT NULL,
        qty INTEGER NOT NULL,
        charges REAL NOT NULL DEFAULT 0.0,
        pnl REAL NOT NULL,
        pnl_pct REAL NOT NULL,
        exit_reason TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES backtest_runs(id) ON DELETE CASCADE
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS strategy_definitions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        name TEXT NOT NULL,
        strategy_key TEXT NOT NULL,
        params_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bt_trades_run ON backtest_trades(run_id)")


def _migration_004_phase6_learning_and_tax(conn):
    """Add Learning Academy progress/quizzes and effective-date configurable Indian tax_rules."""
    conn.execute("""CREATE TABLE IF NOT EXISTS learning_progress (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        lesson_id TEXT NOT NULL,
        completed_at TEXT NOT NULL,
        UNIQUE(user_id, lesson_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS quiz_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL DEFAULT 1,
        quiz_id TEXT NOT NULL,
        score INTEGER NOT NULL,
        total INTEGER NOT NULL,
        passed INTEGER NOT NULL DEFAULT 0,
        attempted_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tax_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_category TEXT NOT NULL,
        gain_type TEXT NOT NULL,
        min_holding_days INTEGER NOT NULL,
        max_holding_days INTEGER,
        tax_rate_pct REAL,
        exemption_limit REAL NOT NULL DEFAULT 0.0,
        effective_from TEXT NOT NULL,
        effective_to TEXT,
        source_ref TEXT NOT NULL,
        last_verified_date TEXT NOT NULL,
        is_verified INTEGER NOT NULL DEFAULT 1,
        notes TEXT,
        UNIQUE(asset_category, gain_type, effective_from)
    )""")

    # Seed effective-date Indian capital gains rules (Finance Act 2024 onwards, effective 2024-07-23)
    rules = [
        ("EQUITY_DELIVERY", "STCG", 0, 365, 20.0, 0.0, "2024-07-23", None, "Section 111A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "Listed equity shares / equity ETFs with STT paid."),
        ("EQUITY_DELIVERY", "LTCG", 366, None, 12.5, 125000.0, "2024-07-23", None, "Section 112A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "₹1,25,000 aggregate annual exemption across equity & equity MF LTCG."),
        ("EQUITY_ETF", "STCG", 0, 365, 20.0, 0.0, "2024-07-23", None, "Section 111A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "Listed Indian equity ETFs."),
        ("EQUITY_ETF", "LTCG", 366, None, 12.5, 125000.0, "2024-07-23", None, "Section 112A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "Shared ₹1,25,000 annual exemption under Sec 112A."),
        ("MUTUAL_FUND_EQUITY", "STCG", 0, 365, 20.0, 0.0, "2024-07-23", None, "Section 111A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "Equity-oriented mutual funds (>=65% domestic equity)."),
        ("MUTUAL_FUND_EQUITY", "LTCG", 366, None, 12.5, 125000.0, "2024-07-23", None, "Section 112A, Income Tax Act (Finance Act 2024)", "2026-12-01", 1, "Shared ₹1,25,000 annual exemption under Sec 112A."),
        ("INTRADAY_EQUITY", "SPECULATIVE_BUSINESS", 0, 0, None, 0.0, "2024-07-23", None, "Section 43(5), Income Tax Act", "2026-12-01", 1, "Taxed at applicable income tax slab rate; requires manual review."),
        ("DIVIDEND", "OTHER_SOURCES", 0, None, None, 0.0, "2024-07-23", None, "Section 56, Income Tax Act", "2026-12-01", 1, "Taxed at applicable income tax slab rate (TDS 10% above ₹5,000/company)."),
    ]
    conn.executemany("""INSERT OR IGNORE INTO tax_rules (
        asset_category, gain_type, min_holding_days, max_holding_days, tax_rate_pct,
        exemption_limit, effective_from, effective_to, source_ref, last_verified_date, is_verified, notes
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rules)

    conn.execute("CREATE INDEX IF NOT EXISTS idx_lp_user ON learning_progress(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_qa_user ON quiz_attempts(user_id)")


def _migration_005_phase7_multiuser_isolation(conn):
    """
    Upgrade schema for multi-user authentication and strict per-user data isolation.
    Preserves 100% of existing owner (user_id=1) account, holdings, positions, MF holdings, and orders.
    """
    # 1. Extend users table with approval_status
    u_cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "approval_status" not in u_cols:
        conn.execute("ALTER TABLE users ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'APPROVED'")

    # 2. Add user_id to orders table (existing rows default to owner user_id=1)
    o_cols = [r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()]
    if "user_id" not in o_cols:
        conn.execute("ALTER TABLE orders ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, id)")

    # 3. Ensure account table has user_id column (owner id=1 -> user_id=1)
    a_cols = [r["name"] for r in conn.execute("PRAGMA table_info(account)").fetchall()]
    if "user_id" not in a_cols:
        conn.execute("ALTER TABLE account ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_account_user ON account(user_id)")

    # 4. Rebuild holdings with composite PK (user_id, symbol) preserving all rows
    h_cols = [r["name"] for r in conn.execute("PRAGMA table_info(holdings)").fetchall()]
    if "user_id" not in h_cols:
        conn.execute("""CREATE TABLE holdings_v2 (
            user_id INTEGER NOT NULL DEFAULT 1,
            symbol TEXT NOT NULL,
            name TEXT,
            qty INTEGER,
            avg_price REAL,
            PRIMARY KEY (user_id, symbol),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )""")
        conn.execute("INSERT INTO holdings_v2 (user_id, symbol, name, qty, avg_price) SELECT 1, symbol, name, qty, avg_price FROM holdings")
        conn.execute("DROP TABLE holdings")
        conn.execute("ALTER TABLE holdings_v2 RENAME TO holdings")

    # 5. Rebuild positions with composite PK (user_id, symbol) preserving all rows
    p_cols = [r["name"] for r in conn.execute("PRAGMA table_info(positions)").fetchall()]
    if "user_id" not in p_cols:
        conn.execute("""CREATE TABLE positions_v2 (
            user_id INTEGER NOT NULL DEFAULT 1,
            symbol TEXT NOT NULL,
            name TEXT,
            qty INTEGER,
            avg_price REAL,
            PRIMARY KEY (user_id, symbol),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )""")
        conn.execute("INSERT INTO positions_v2 (user_id, symbol, name, qty, avg_price) SELECT 1, symbol, name, qty, avg_price FROM positions")
        conn.execute("DROP TABLE positions")
        conn.execute("ALTER TABLE positions_v2 RENAME TO positions")

    # 6. Rebuild mf_holdings with composite PK (user_id, scheme_code) preserving all rows
    m_cols = [r["name"] for r in conn.execute("PRAGMA table_info(mf_holdings)").fetchall()]
    if "user_id" not in m_cols:
        conn.execute("""CREATE TABLE mf_holdings_v2 (
            user_id INTEGER NOT NULL DEFAULT 1,
            scheme_code TEXT NOT NULL,
            scheme_name TEXT,
            units REAL,
            avg_nav REAL,
            PRIMARY KEY (user_id, scheme_code),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )""")
        conn.execute("INSERT INTO mf_holdings_v2 (user_id, scheme_code, scheme_name, units, avg_nav) SELECT 1, scheme_code, scheme_name, units, avg_nav FROM mf_holdings")
        conn.execute("DROP TABLE mf_holdings")
        conn.execute("ALTER TABLE mf_holdings_v2 RENAME TO mf_holdings")

    # 7. Auth & Security tables: user_sessions, invite_codes, password_reset_tokens
    conn.execute("""CREATE TABLE IF NOT EXISTS user_sessions (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        csrf_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        is_revoked INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS invite_codes (
        code TEXT PRIMARY KEY,
        created_by INTEGER NOT NULL DEFAULT 1,
        used_by INTEGER,
        is_used INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        expires_at TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS password_reset_tokens (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        is_used INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON user_sessions(user_id)")

MIGRATIONS = [
    ("001_v1_baseline", _migration_001_v1_baseline),
    ("002_phase1_foundation", _migration_002_phase1_foundation),
    ("003_phase5_backtest_trades", _migration_003_phase5_backtest_trades),
    ("004_phase6_learning_and_tax", _migration_004_phase6_learning_and_tax),
    ("005_phase7_multiuser_isolation", _migration_005_phase7_multiuser_isolation),
]

def run_migrations(db_path=None):
    path = db_path or Config.DB_PATH
    conn = get_connection(path)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )""")
        applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        pending = [(v, fn) for v, fn in MIGRATIONS if v not in applied]

        if pending and os.path.exists(path) and os.path.getsize(path) > 0:
            create_database_backup(path, tag="pre_migration")

        for version, fn in pending:
            try:
                conn.execute("BEGIN IMMEDIATE")
                fn(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utc_now_iso()),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()


def list_database_backups(backup_dir=None):
    bdir = backup_dir or Config.BACKUP_DIR
    if not os.path.exists(bdir):
        return []
    out = []
    for fn in sorted(os.listdir(bdir), reverse=True):
        if fn.endswith(".db"):
            full = os.path.join(bdir, fn)
            out.append({
                "filename": fn,
                "size_bytes": os.path.getsize(full),
                "modified_utc": datetime.datetime.fromtimestamp(os.path.getmtime(full), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    return out

def restore_database_backup(backup_filename, db_path=None, backup_dir=None):
    """
    Safely restore a SQLite backup file.
    - Rejects path traversal.
    - Verifies SQLite file header before overwriting.
    - Always creates an additional pre_restore backup of the current database first.
    """
    if not backup_filename or "/" in backup_filename or "\\" in backup_filename or not backup_filename.endswith(".db"):
        return False, "Invalid backup filename.", None

    bdir = backup_dir or Config.BACKUP_DIR
    src_path = os.path.join(bdir, backup_filename)
    if not os.path.exists(src_path):
        return False, "Backup file not found.", None

    # Validate SQLite magic header
    with open(src_path, "rb") as f:
        header = f.read(16)
    if header != b"SQLite format 3\x00":
        return False, "Selected file is not a valid SQLite database.", None

    target_db = db_path or Config.DB_PATH
    safety_backup = None
    if os.path.exists(target_db):
        os.makedirs(bdir, exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
        safety_name = f"trade_sim_pre_restore_{ts}.db"
        safety_backup = os.path.join(bdir, safety_name)
        shutil.copy2(target_db, safety_backup)

    # Remove WAL/SHM sidecar files if present so restored DB opens cleanly
    for suffix in ("-wal", "-shm"):
        sidecar = target_db + suffix
        if os.path.exists(sidecar):
            try:
                os.remove(sidecar)
            except Exception:
                pass

    shutil.copy2(src_path, target_db)
    return True, f"Database restored from {backup_filename}. Safety backup saved.", safety_backup

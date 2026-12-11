import os
import secrets

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

class Config:
    SECRET_KEY = os.environ.get("TRADESIM_SECRET_KEY") or secrets.token_hex(32)
    DB_PATH = os.environ.get("TRADESIM_DB_PATH") or os.path.join(BASE_DIR, "trade_sim.db")
    BACKUP_DIR = os.environ.get("TRADESIM_BACKUP_DIR") or os.path.join(BASE_DIR, "backups")
    HOST = os.environ.get("TRADESIM_HOST", "127.0.0.1")
    PORT = int(os.environ.get("TRADESIM_PORT", "5001"))
    DEBUG = os.environ.get("TRADESIM_DEBUG", "false").lower() == "true"

    # Market Data Engine settings
    PRICE_CACHE_TTL_SECONDS = int(os.environ.get("TRADESIM_PRICE_TTL", "60"))
    OHLC_CACHE_TTL_SECONDS = int(os.environ.get("TRADESIM_OHLC_TTL", "300"))
    MF_NAV_CACHE_TTL_SECONDS = int(os.environ.get("TRADESIM_MF_TTL", "3600"))
    HTTP_TIMEOUT_SECONDS = int(os.environ.get("TRADESIM_HTTP_TIMEOUT", "8"))
    MAX_RETRIES = int(os.environ.get("TRADESIM_MAX_RETRIES", "2"))

    # Pending order worker interval (seconds)
    ORDER_WORKER_INTERVAL_SECONDS = int(os.environ.get("TRADESIM_WORKER_INTERVAL", "20"))
    ENABLE_ORDER_WORKER = os.environ.get("TRADESIM_ENABLE_WORKER", "true").lower() == "true"

    # Phase 7: Multi-User Authentication & Security settings
    REQUIRE_AUTH = os.environ.get("TRADESIM_REQUIRE_AUTH", "false").lower() == "true"
    SESSION_TTL_HOURS = int(os.environ.get("TRADESIM_SESSION_TTL_HOURS", "24"))
    SESSION_COOKIE_NAME = "tradesim_session"
    SESSION_COOKIE_SECURE = os.environ.get("TRADESIM_COOKIE_SECURE", "false").lower() == "true"
    LOGIN_RATE_LIMIT_MAX = int(os.environ.get("TRADESIM_LOGIN_MAX_ATTEMPTS", "10"))
    LOGIN_RATE_LIMIT_WINDOW_SEC = int(os.environ.get("TRADESIM_LOGIN_WINDOW_SEC", "300"))

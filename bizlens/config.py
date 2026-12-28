"""Application configuration for BizLens (local, single-user MVP)."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
INSTANCE_DIR = BASE_DIR / "instance"
DEFAULT_DB_PATH = INSTANCE_DIR / "bizlens.db"

# Default business analysis thresholds
DEFAULT_DEAD_STOCK_DAYS = 90
MIN_DEAD_STOCK_DAYS = 1
MAX_DEAD_STOCK_DAYS = 3650
LOW_MARGIN_THRESHOLD_PCT = "15.00"
LOW_STOCK_THRESHOLD = 5

# Currency display options (display symbol switch only — no exchange-rate conversion)
DEFAULT_CURRENCY_CODE = "USD"
SUPPORTED_CURRENCIES: dict[str, dict[str, str]] = {
    "INR": {"symbol": "₹", "option_label": "INR (₹)"},
    "USD": {"symbol": "$", "option_label": "USD ($)"},
    "EUR": {"symbol": "€", "option_label": "EUR (€)"},
    "GBP": {"symbol": "£", "option_label": "GBP (£)"},
    "AED": {"symbol": "AED ", "option_label": "AED (UAE Dirham)"},
    "JPY": {"symbol": "¥", "option_label": "JPY (¥)"},
    "CAD": {"symbol": "CA$", "option_label": "CAD (CA$)"},
    "AUD": {"symbol": "A$", "option_label": "AUD (A$)"},
    "SGD": {"symbol": "S$", "option_label": "SGD (S$)"},
}
CURRENCY_SYMBOL = os.environ.get("BIZLENS_CURRENCY_SYMBOL", "$")

# Security defaults
MAX_TEXT_LENGTH = 120
MAX_SKU_LENGTH = 40
MAX_REF_LENGTH = 60
MAX_CONTACT_LENGTH = 120
MAX_NOTE_LENGTH = 200
MOVEMENTS_PER_PAGE = 50
MAX_MONEY_VALUE = "999999999.99"
MAX_QUANTITY = 1_000_000
MAX_CSV_UPLOAD_BYTES = 512 * 1024  # 512 KB
MAX_CSV_ROWS = 2000
CSV_PREVIEW_TTL_SECONDS = 900  # 15 minutes


class Config:
    """Default Flask configuration locked down for local single-user use."""

    SECRET_KEY = os.environ.get("BIZLENS_SECRET_KEY") or secrets.token_hex(32)
    DATABASE_PATH = os.environ.get("BIZLENS_DATABASE_PATH") or str(DEFAULT_DB_PATH)
    CURRENCY_SYMBOL = CURRENCY_SYMBOL
    DEFAULT_DEAD_STOCK_DAYS = DEFAULT_DEAD_STOCK_DAYS

    # Safe cookie defaults for localhost HTTP.
    # Set SESSION_COOKIE_SECURE = True when deploying behind HTTPS.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False

    # Reject unexpectedly large form payloads
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1 MB
    TESTING = False


class TestConfig(Config):
    """Configuration overrides for automated tests."""

    TESTING = True
    SECRET_KEY = "test-only-ephemeral-key-not-for-production"
    CSRF_ENABLED = True

"""Test settings — SQLite in-memory, no external services required.

Loaded by pytest (see ``pyproject.toml`` → ``[tool.pytest.ini_options]``).

The suite must be **hermetic**: it may not read the developer's ``.env`` or the
ambient shell, or tests silently pass locally and fail in CI. So the values
below are hard-coded and applied with :data:`override=True` *after* the base
module has loaded ``.env``.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from .base import *  # noqa: F403,F401

# Base already ran load_dotenv() (which reads .env and does not override the
# shell). Re-loading .env.test with override=True makes the suite deterministic
# regardless of what the developer has exported.
_ENV_TEST = Path(__file__).resolve().parents[2] / ".env.test"
if _ENV_TEST.exists():
    load_dotenv(_ENV_TEST, override=True)

DEBUG = False

# In-memory SQLite keeps the test suite fast and dependency-free.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Celery runs tasks inline during tests.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# Faster password hashing in tests.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Webhook tests must not depend on host env secrets.
BALE_WEBHOOK_SECRET = ""
TELEGRAM_WEBHOOK_SECRET = ""
RUBIKA_WEBHOOK_SECRET = ""

# Encryption key for test environment (32 url-safe base64-encoded bytes)
os.environ.setdefault(
    "SYSTEM_CONFIG_ENCRYPTION_KEY", "dGVzdC1lbmNyeXB0aW9uLWtleS10aHJlZTItdGhyZWU="
)

# --- deterministic platform/token state ------------------------------------
# Tests build real connector objects, so these must never be empty; no test
# ever calls the network (the connector is patched or the API is unreachable).
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token:hermetic"
os.environ["TELEGRAM_API_BASE"] = "https://api.telegram.org"
os.environ["BALE_BOT_TOKEN"] = "test-token:hermetic"
os.environ["BALE_API_BASE"] = "https://tapi.bale.ai/"
os.environ.setdefault("BALE_ENABLED", "false")
os.environ.setdefault("TELEGRAM_ENABLED", "true")
os.environ.setdefault("ACTIVE_PLATFORM", "telegram")
os.environ.setdefault("BALE_ADMIN_USER_ID", "259162804")
os.environ.setdefault("TELEGRAM_ADMIN_USER_ID", "1008962574")
os.environ.setdefault("PAYMENT_MODE", "card")
os.environ.setdefault("BALE_PROVIDER_TOKEN", "")
os.environ.setdefault("AI_API_KEY", "")

# The suite is hermetic: the throttle windows are effectively disabled by
# default so a test that posts dozens of updates never trips the limiter of
# another test. `tests/test_rate_limiting.py` lowers them per test instead.
RATE_LIMIT_PER_MIN = 100_000
RATE_LIMIT_PER_HOUR = 100_000
AI_RATE_LIMIT_PER_MIN = 100_000
FILE_RATE_LIMIT_PER_MIN = 100_000
os.environ.setdefault("PAYMENT_SANDBOX", "true")

"""Test settings — SQLite in-memory, no external services required.

Loaded by pytest (see ``pyproject.toml`` → ``[tool.pytest.ini_options]``).
Kept separate from ``dev``/``prod`` so tests never touch MySQL or Redis.
"""

from .base import *  # noqa: F403,F401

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

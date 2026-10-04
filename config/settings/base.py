import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Feature flags must be resolved after load_dotenv() so that .env values are honoured.
from config.feature_flags import FEATURE_FLAGS  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent.parent.parent

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "change-me")
DEBUG = os.getenv("DJANGO_DEBUG", "False").lower() == "true"
ALLOWED_HOSTS = [h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", "*").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    # [DISABLED:JWT_API] JWT authentication is not needed for webhook-only operation.
    # Re-enable with FEATURE_JWT_API=true (also re-adds the /api/v1/accounts/ endpoints).
    *(["rest_framework_simplejwt"] if FEATURE_FLAGS["JWT_API"] else []),
    "apps.accounts",
    "apps.bridge",
    "apps.chat",
    "apps.core",
    "apps.wallet",
    "apps.payments",
    "apps.subscriptions",
    "apps.adminpanel",
    "apps.users",
    "apps.files",
    "apps.support",
    # Commercial engine (plans API, coupons, quotas) + analytics dashboard.
    "apps.billing",
    "apps.analytics",
    # Operational event log + Telegram log channel (channel approvals).
    "apps.logs",
    # Multi-key AI gateway: rotating provider credentials + owner-only CRUD.
    "apps.ai",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Error monitor: per-request trace id + stray-5xx capture.
    # Re-enable: FEATURE_ERROR_MONITOR=true
    *(["apps.core.errors.ErrorCaptureMiddleware"] if FEATURE_FLAGS["ERROR_MONITOR"] else []),
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASE_ENGINE = os.getenv("DB_ENGINE", "django.db.backends.mysql")

# [DISABLED:DB_MYSQL_DEFAULTS] The utf8mb4 charset option is MySQL-specific; passing it to
# SQLite/PostgreSQL raises TypeError. Re-enable by setting DB_ENGINE to a MySQL backend.
DATABASE_OPTIONS: dict = (
    {"charset": "utf8mb4", "init_command": "SET sql_mode='STRICT_TRANS_TABLES'"}
    if DATABASE_ENGINE.endswith("mysql")
    else {}
)

DATABASES = {
    "default": {
        "ENGINE": DATABASE_ENGINE,
        "NAME": os.getenv("DB_NAME", os.getenv("MYSQL_DATABASE", "bot_backend")),
        "USER": os.getenv("MYSQL_USER", "root"),
        "PASSWORD": os.getenv("MYSQL_PASSWORD", "root"),
        "HOST": os.getenv("MYSQL_HOST", "127.0.0.1"),
        "PORT": os.getenv("MYSQL_PORT", "3306"),
        "OPTIONS": DATABASE_OPTIONS,
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fa-ir"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"

# [DISABLED:JWT_API] JWT authentication is disabled in v1 (webhooks are AllowAny).
# Re-enable with FEATURE_JWT_API=true — restores JWT auth + IsAuthenticated-by-default API.
REST_FRAMEWORK: dict[str, object]
if FEATURE_FLAGS["JWT_API"]:
    REST_FRAMEWORK = {
        "DEFAULT_AUTHENTICATION_CLASSES": (
            "rest_framework_simplejwt.authentication.JWTAuthentication",
        ),
        "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    }
else:
    # No auth classes: any endpoint that still requires authentication is unreachable
    # instead of becoming public. Webhook views set AllowAny explicitly and keep working.
    REST_FRAMEWORK = {
        "DEFAULT_AUTHENTICATION_CLASSES": (),
        "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    }

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
# [DISABLED:ASYNC_TASKS] Celery/Redis disabled → every task runs synchronously in-process
# (eager mode), so the bot works without a broker. Re-enable with FEATURE_ASYNC_TASKS=true.
CELERY_TASK_ALWAYS_EAGER = (not FEATURE_FLAGS["ASYNC_TASKS"]) or (
    os.getenv("CELERY_TASK_ALWAYS_EAGER", "False").lower() == "true"
)
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "300"))

# --- per-user rate limiting (flag RATE_LIMITING) ---------------------------
# Sliding windows enforced by apps/core/ratelimit.py in front of the webhook,
# the AI gateway and the file tools. `0` switches a window off.
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "30"))
RATE_LIMIT_PER_HOUR = int(os.getenv("RATE_LIMIT_PER_HOUR", "100"))
AI_RATE_LIMIT_PER_MIN = int(os.getenv("AI_RATE_LIMIT_PER_MIN", "20"))
FILE_RATE_LIMIT_PER_MIN = int(os.getenv("FILE_RATE_LIMIT_PER_MIN", "20"))

# --- AI token quotas (flag AI_QUOTAS) --------------------------------------
# Tier ceilings in tokens (input + output) for the daily and the monthly
# window. A plan's `quotas` payload (`ai_tokens_per_day` /
# `ai_tokens_per_month`) overrides these; `0` means "unlimited".
AI_TOKENS_PER_DAY_FREE = int(os.getenv("AI_TOKENS_PER_DAY_FREE", "40000"))
AI_TOKENS_PER_MONTH_FREE = int(os.getenv("AI_TOKENS_PER_MONTH_FREE", "800000"))
AI_TOKENS_PER_DAY_PAID = int(os.getenv("AI_TOKENS_PER_DAY_PAID", "400000"))
AI_TOKENS_PER_MONTH_PAID = int(os.getenv("AI_TOKENS_PER_MONTH_PAID", "8000000"))

# --- universal file suite (flag FILE_TOOLS_SUITE) --------------------------
# Upper bound of one tool run: the async executor hands the file back (with a
# Persian message) instead of blocking a gunicorn worker forever.
FILE_TOOL_TIMEOUT_SECONDS = int(os.getenv("FILE_TOOL_TIMEOUT_SECONDS", "120"))
FILE_TOOL_WORKERS = int(os.getenv("FILE_TOOL_WORKERS", "4"))

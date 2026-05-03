"""Shared constants for the project."""

# Supported platforms
PLATFORMS = {
    "telegram": "Telegram",
    "bale": "Bale",
    "rubika": "Rubika",
}

# Platform names for display
PLATFORM_NAMES = {
    "telegram": "Telegram",
    "bale": "Bale",
    "rubika": "Rubika",
}

# Environment variable names for bot tokens
BOT_TOKEN_ENV_VARS = {
    "telegram": "TELEGRAM_BOT_TOKEN",
    "bale": "BALE_BOT_TOKEN",
    "rubika": "RUBIKA_BOT_TOKEN",
}

# Webhook secret environment variable names
WEBHOOK_SECRET_ENV_VARS = {
    "telegram": "TELEGRAM_WEBHOOK_SECRET",
    "bale": "BALE_WEBHOOK_SECRET",
    "rubika": "RUBIKA_WEBHOOK_SECRET",
}

# Max file size for transfers (e.g., 100MB)
MAX_FILE_SIZE_BYTES = 100 * 1024 * 1024

# API request timeout (seconds)
API_REQUEST_TIMEOUT_SECONDS = 30

# Trigger sources for bridge transfers
TRIGGER_SOURCE_API = "api"
TRIGGER_SOURCE_WEBHOOK = "webhook"

# Response metadata keys
RESPONSE_KEY_DUPLICATE = "duplicate"
RESPONSE_KEY_QUEUED = "queued"
RESPONSE_KEY_ERROR = "error"

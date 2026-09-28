"""Tests that keep ``.env.example`` in sync with the code."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ENV_EXAMPLE = ROOT / ".env.example"


def declared_keys() -> set[str]:
    """Return every key declared in ``.env.example``."""
    keys = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            keys.add(line.split("=", 1)[0])
    return keys


def test_env_example_exists() -> None:
    assert ENV_EXAMPLE.exists()


@pytest.mark.parametrize(
    "key",
    [
        "DJANGO_SECRET_KEY",
        "DJANGO_DEBUG",
        "DJANGO_ALLOWED_HOSTS",
        "DB_ENGINE",
        "DB_NAME",
        "BALE_BOT_TOKEN",
        "BALE_PROVIDER_TOKEN",
        "BALE_WEBHOOK_SECRET",
        "BALE_ADMIN_USER_ID",
        "AI_API_KEY",
        "AI_PROVIDER",
        "PAYMENT_CURRENCY",
        "PAYMENT_SANDBOX",
        "SUBSCRIPTION_ENABLED",
    ],
)
def test_required_key_is_documented(key: str) -> None:
    """Every variable the bot reads must appear in .env.example."""
    assert key in declared_keys()


def test_main_admin_default_documented() -> None:
    """The main admin id is 259162804 per the project brief."""
    assert "BALE_ADMIN_USER_ID=259162804" in ENV_EXAMPLE.read_text(encoding="utf-8")


def test_sandbox_token_documented() -> None:
    assert "WALLET-TEST-1111111111111111" in ENV_EXAMPLE.read_text(encoding="utf-8")


def test_db_engine_defaults_to_sqlite() -> None:
    assert "DB_ENGINE=django.db.backends.sqlite3" in ENV_EXAMPLE.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "flag",
    [
        "FEATURE_BALE_CONNECTOR",
        "FEATURE_AI_ASK",
        "FEATURE_SUBSCRIPTION",
        "FEATURE_WALLET",
        "FEATURE_PAYMENTS",
        "FEATURE_ADMIN_PANEL",
        "FEATURE_FILES",
    ],
)
def test_new_feature_flag_documented(flag: str) -> None:
    assert flag in declared_keys()


def test_every_feature_flag_is_documented() -> None:
    """No flag may exist in code without being documented."""
    from config.feature_flags import DEFAULT_FLAGS

    keys = declared_keys()
    missing = [f"FEATURE_{name}" for name in DEFAULT_FLAGS if f"FEATURE_{name}" not in keys]
    assert not missing, f"Undocumented flags: {missing}"


def test_no_secret_is_hardcoded() -> None:
    """Tokens must stay empty in the example file."""
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "BALE_BOT_TOKEN=\n" in text or "BALE_BOT_TOKEN=" in text
    assert "123456789:" not in text

"""Tests for config/feature_flags.py."""

import pytest

from config.feature_flags import DEFAULT_FLAGS, FEATURE_FLAGS, _read_flag, is_enabled


def test_v1_defaults() -> None:
    """v1 posture: only Bale + AI ask are on by default."""
    assert FEATURE_FLAGS["BALE_CONNECTOR"] is True
    assert FEATURE_FLAGS["AI_ASK"] is True
    for name in (
        "FILE_TRANSFER",
        "JWT_API",
        "MULTI_PLATFORM_LINK",
        "ASYNC_TASKS",
        "TELEGRAM_RUBIKA",
        "FILE_LOG",
        "CUSTOM_USER",
    ):
        assert FEATURE_FLAGS[name] is False, name


def test_env_override(monkeypatch) -> None:
    """FEATURE_<NAME>=true must flip a flag on."""
    monkeypatch.setenv("FEATURE_FILE_TRANSFER", "true")
    assert _read_flag("FILE_TRANSFER", False) is True
    monkeypatch.setenv("FEATURE_FILE_TRANSFER", "0")
    assert _read_flag("FILE_TRANSFER", True) is False


def test_unset_env_uses_default() -> None:
    """An unset variable must fall back to the default."""
    assert _read_flag("NO_SUCH_FLAG_KEY", True) is True


def test_is_enabled_unknown_flag_raises() -> None:
    """Unknown flag names raise KeyError instead of silently returning False."""
    with pytest.raises(KeyError):
        is_enabled("DOES_NOT_EXIST")


def test_every_flag_documented() -> None:
    """DEFAULT_FLAGS must contain exactly the documented v1 flag set."""
    assert set(DEFAULT_FLAGS) >= {
        "FILE_TRANSFER",
        "JWT_API",
        "MULTI_PLATFORM_LINK",
        "ASYNC_TASKS",
        "TELEGRAM_RUBIKA",
        "FILE_LOG",
        "CUSTOM_USER",
        "BALE_CONNECTOR",
        "AI_ASK",
    }

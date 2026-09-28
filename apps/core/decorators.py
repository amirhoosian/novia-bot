"""Core decorators for graceful feature handling."""

from __future__ import annotations

import os
from collections.abc import Callable
from functools import wraps
from typing import Any

from django.conf import settings

#: Default Persian message used when a required key is missing.
DEFAULT_UNDER_DEV_MSG = "🚧 {feature} در حال راه‌اندازی است."


def _env_value(var: str) -> str:
    """Return the value of ``var`` from the environment or Django settings.

    Args:
        var: Environment variable name.

    Returns:
        The trimmed value, or an empty string when unset.
    """
    value = os.environ.get(var) or getattr(settings, var, None) or ""
    return str(value).strip()


def missing_env_vars(required_env_vars: list[str] | tuple[str, ...]) -> list[str]:
    """Return the list of required env vars that are unset or empty.

    Args:
        required_env_vars: Names of the environment variables to check.

    Returns:
        Names of the variables that are missing (empty list when all are set).
    """
    return [var for var in required_env_vars if not _env_value(var)]


def feature_ready(
    required_env_vars: list[str] | tuple[str, ...],
    feature_name: str,
    maintenance_msg: str | None = None,
) -> Callable:
    """
    Decorator to check if a feature is ready (required env vars set).

    A missing key never raises: the user receives a friendly Persian
    "under development" message instead.

    Args:
        required_env_vars: List of environment variable names required for the feature.
        feature_name: Human-readable feature name for error messages.
        maintenance_msg: Custom message when feature is not ready.
            Defaults to Persian "under development" message.

    Returns:
        Decorated function that checks env vars before executing.

    Usage:
        @feature_ready(["AI_API_KEY"], "هوش مصنوعی")
        def handle_ask(self, chat_id, user_id, command):
            ...

        @feature_ready(["BALE_PROVIDER_TOKEN"], "سیستم پرداخت")
        def handle_subscribe(self, chat_id, user_id, command):
            ...
    """
    default_msg = DEFAULT_UNDER_DEV_MSG

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if missing_env_vars(required_env_vars):
                msg = maintenance_msg or default_msg.format(feature=feature_name)
                # Try to get self (CommandHandler instance) to send message
                self = args[0] if args else None
                chat_id = args[1] if len(args) > 1 else None
                if self and chat_id is not None and hasattr(self, "send_message"):
                    self.send_message(chat_id, msg)
                return None

            return func(*args, **kwargs)

        wrapper.__required_env_vars__ = list(required_env_vars)  # type: ignore[attr-defined]
        wrapper.__feature_name__ = feature_name  # type: ignore[attr-defined]
        return wrapper

    return decorator

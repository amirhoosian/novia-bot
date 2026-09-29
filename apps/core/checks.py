"""Startup sanity checks surfaced through ``manage.py check``.

A misconfigured deployment should say so loudly rather than accepting updates
nobody can answer.
"""

from __future__ import annotations

from django.core.checks import Warning as CheckWarning
from django.core.checks import register

#: Registry key for our checks.
CHECK_ID = "nodia.W001"


def platform_switch_check(app_configs=None, **kwargs) -> list:
    """Warn when the active platform is disabled or lacks a token.

    Args:
        app_configs: Unused (Django passes it).
        **kwargs: Unused (Django passes extra report flags).

    Returns:
        A list of :class:`django.core.checks.Warning` messages.
    """
    import os

    from apps.core.permissions import default_platform, platform_enabled, platform_switch_report

    messages: list = []

    active = default_platform()
    if not platform_enabled(active):
        messages.append(
            CheckWarning(
                f"ACTIVE_PLATFORM is '{active}' but {active.upper()}_ENABLED is off — "
                "the bot will not answer anywhere. Set it to true.",
                hint=f"Set {active.upper()}_ENABLED=true in .env",
                id=f"{CHECK_ID}.active-platform-disabled",
            )
        )

    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
        messages.append(
            CheckWarning(
                "TELEGRAM_BOT_TOKEN is not set — Telegram will not be able to send messages.",
                hint="Get a token from @BotFather and put it in .env",
                id=f"{CHECK_ID}.missing-telegram-token",
            )
        )

    disabled = [name for name, on in platform_switch_report().items() if not on]
    if disabled:
        messages.append(
            CheckWarning(
                f"Platforms currently disabled: {', '.join(disabled)}. "
                "Their code is intact; set <PLATFORM>_ENABLED=true to bring one back.",
                hint="See docs/DISABLED_FEATURES.md",
                id=f"{CHECK_ID}.platforms-disabled",
            )
        )
    return messages


# Importing a check module is not enough; Django needs it registered.
register(platform_switch_check)

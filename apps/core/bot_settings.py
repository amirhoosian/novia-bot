"""Runtime switches the SuperAdmin can flip without a redeploy.

Three concerns live here:

* **global maintenance** — the bot-wide kill switch. When it is on, every
  update is answered with a single Persian notice (customisable) and nothing
  else runs, so a broken deploy can be parked from the phone;
* **sales window** — pauses plan purchases and wallet top-ups while keeping
  the rest of the bot alive (support tickets, file tools, admin panel);
* **per-feature access for admins** stays in
  :mod:`apps.adminpanel` (permission lists), never here.

Every read degrades to the documented default when the table is unavailable,
because a configuration store that raises takes the whole webhook down.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: Kill switch: bot answers with :func:`maintenance_message` only.
MAINTENANCE_KEY = "global_bot_maintenance"

#: The notice shown while the kill switch is on.
MAINTENANCE_MESSAGE_KEY = "maintenance_message"

#: Sales window: ``off`` refuses plan purchases and wallet top-ups.
SALES_KEY = "sales_open"

#: Default maintenance notice (the wording the product owner specified).
DEFAULT_MAINTENANCE_MESSAGE = "ربات در حال به‌روزرسانی می‌باشد، لطفا ساعاتی دیگر تلاش کنید."

#: Key → default value. Missing keys and unreachable tables fall back here.
DEFAULTS: dict[str, str] = {
    MAINTENANCE_KEY: "off",
    MAINTENANCE_MESSAGE_KEY: DEFAULT_MAINTENANCE_MESSAGE,
    SALES_KEY: "on",
}

#: Values that count as ``True`` (same strict set the platform switch uses).
TRUTHY = {"1", "true", "yes", "on", "enable", "enabled"}


def truthy(value: str | None) -> bool:
    """Parse a stored switch value strictly.

    Args:
        value: Raw stored text (``on``, ``off``, ``true`` …).

    Returns:
        ``True`` only for a recognised affirmative value — anything unknown
        fails **closed**, so a typo can never re-enable a disabled feature.
    """
    return str(value or "").strip().lower() in TRUTHY


def get(key: str) -> str:
    """Read one switch.

    Args:
        key: Machine name; see :data:`MAINTENANCE_KEY` and friends.

    Returns:
        The stored value, or the documented default when the row is missing
        or the table cannot be read.
    """
    default = DEFAULTS.get(key, "")
    try:
        from .models import BotSetting

        setting = BotSetting.objects.filter(key=key).first()
    except Exception as exc:  # table missing/migrating — never break the webhook
        logger.warning("BotSetting %s unreadable (%s); using default", key, exc)
        return default
    return setting.value if setting is not None else default


def set_value(key: str, value: str, *, updated_by: str = "") -> str:
    """Persist a switch.

    Args:
        key: Machine name.
        value: New raw value (booleans as ``on`` / ``off``).
        updated_by: Admin id making the change.

    Returns:
        The value that was stored.
    """
    from .models import BotSetting

    BotSetting.set(key, str(value), updated_by=updated_by)
    logger.info("BotSetting %s=%r by %s", key, value, updated_by or "system")
    return str(value)


def is_on(key: str, *, default: bool = False) -> bool:
    """Read a boolean switch.

    Args:
        key: Machine name.
        default: Returned when the store cannot be read.

    Returns:
        The strict boolean interpretation of the stored value.
    """
    try:
        return truthy(get(key))
    except Exception:  # pragma: no cover - get() already guards every path
        return default


def maintenance_enabled() -> bool:
    """Return whether the global kill switch is on."""
    return is_on(MAINTENANCE_KEY)


def maintenance_message() -> str:
    """Return the notice shown while the kill switch is on."""
    return get(MAINTENANCE_MESSAGE_KEY).strip() or DEFAULT_MAINTENANCE_MESSAGE


def sales_open() -> bool:
    """Return whether plan/top-up sales are currently allowed."""
    return is_on(SALES_KEY, default=True)


def set_maintenance(*, enabled: bool, message: str = "", updated_by: str = "") -> str:
    """Turn the global kill switch on or off.

    Args:
        enabled: ``True`` parks the bot behind the notice.
        message: Optional replacement notice (kept when empty).
        updated_by: Admin id making the change.

    Returns:
        The notice that is now in effect.
    """
    set_value(MAINTENANCE_KEY, "on" if enabled else "off", updated_by=updated_by)
    if message.strip():
        set_value(MAINTENANCE_MESSAGE_KEY, message.strip(), updated_by=updated_by)
    return maintenance_message()


def set_sales(*, open_: bool, updated_by: str = "") -> bool:
    """Open or pause the sales window.

    Args:
        open_: ``True`` allows purchases again.
        updated_by: Admin id making the change.

    Returns:
        The new state.
    """
    set_value(SALES_KEY, "on" if open_ else "off", updated_by=updated_by)
    return sales_open()


def snapshot() -> dict[str, str]:
    """Return every known switch with its current value (admin status view)."""
    return {key: get(key) for key in DEFAULTS}


__all__ = [
    "DEFAULT_MAINTENANCE_MESSAGE",
    "DEFAULTS",
    "MAINTENANCE_KEY",
    "MAINTENANCE_MESSAGE_KEY",
    "SALES_KEY",
    "get",
    "is_on",
    "maintenance_enabled",
    "maintenance_message",
    "sales_open",
    "set_maintenance",
    "set_sales",
    "set_value",
    "snapshot",
    "truthy",
]

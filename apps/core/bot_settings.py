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

from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)

#: Kill switch: bot answers with :func:`maintenance_message` only.
MAINTENANCE_KEY = "global_bot_maintenance"

#: The notice shown while the kill switch is on.
MAINTENANCE_MESSAGE_KEY = "maintenance_message"

#: Sales window: ``off`` refuses plan purchases and wallet top-ups.
SALES_KEY = "sales_open"

#: Per-service visibility switches. A service that is ``off`` is **hidden**
#: from the rendered keyboards entirely (strict visibility policy) instead of
#: being shown as a button that answers "access denied".
AI_KEY = "AI_ENABLED"
FILES_KEY = "FILE_TOOLS_ENABLED"
PAYMENTS_KEY = "PAYMENTS_ENABLED"

#: Every per-service switch, in menu order. Values default to ``on`` so a
#: fresh install behaves exactly like the un-flagged v1 bot.
SERVICE_KEYS: tuple[str, ...] = (AI_KEY, FILES_KEY, PAYMENTS_KEY)

#: The global kill switch in owner-friendly form (``BOT_ENABLED``).
BOT_ENABLED_KEY = "BOT_ENABLED"

#: Targeted support routing. Off by default: every ticket reaches the owner.
ROUTING_KEY = "routing_to_specific_admins"

#: Mandatory channel subscription: off = no join gate is enforced.
MANDATORY_CHANNEL_KEY = "mandatory_channel_subscribe"
#: The channel the gate requires (a ``@username``, id or ``https://t.me/…``).
CHANNEL_KEY = "mandatory_channel_username"

#: Default maintenance notice (the wording the product owner specified).
DEFAULT_MAINTENANCE_MESSAGE = "⚠️ ربات در حال حاضر جهت به‌روزرسانی سیستم موقتاً از دسترس خارج است."

#: Key → default value. Missing keys and unreachable tables fall back here.
DEFAULTS: dict[str, str] = {
    MAINTENANCE_KEY: "off",
    MAINTENANCE_MESSAGE_KEY: DEFAULT_MAINTENANCE_MESSAGE,
    SALES_KEY: "on",
    # Strict visibility: every service is visible until the owner hides it.
    AI_KEY: "on",
    FILES_KEY: "on",
    PAYMENTS_KEY: "on",
    # Targeted support routing: off = every ticket reaches the system owner.
    ROUTING_KEY: "off",
    # Mandatory channel subscription: off = no join gate at all.
    MANDATORY_CHANNEL_KEY: "off",
    CHANNEL_KEY: "",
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


def bot_enabled() -> bool:
    """Return whether the bot is serving users (``BOT_ENABLED``).

    The owner-facing name of the kill switch: ``True`` when the bot is up,
    ``False`` while it is parked behind the maintenance notice.
    """
    return not maintenance_enabled()


def service_on(key: str, *, default: bool = True) -> bool:
    """Return whether one per-service switch currently allows visibility.

    Args:
        key: One of :data:`SERVICE_KEYS`.
        default: Returned when the store cannot be read (``True`` so a store
            failure never hides the whole bot by accident).

    Returns:
        ``True`` when the service must be rendered, ``False`` when it must be
        hidden from the keyboards.
    """
    if key not in DEFAULTS:
        return False
    if not FEATURE_FLAGS.get("SERVICE_TOGGLES", False):
        # [DISABLED:SERVICE_TOGGLES] every service stays visible.
        # Re-enable: FEATURE_SERVICE_TOGGLES=true
        return True
    return is_on(key, default=default)


def service_visible(key: str, *, user_id: str = "", platform: str | None = None) -> bool:
    """Whether a service must be rendered **for this specific user**.

    The owner is never blinded: they keep every button so a hidden service can
    always be turned back on from the panel.

    Args:
        key: One of :data:`SERVICE_KEYS`.
        user_id: Viewer id (empty = no owner exemption needed).
        platform: Platform name, for the owner lookup.

    Returns:
        ``True`` when the button/panel may be rendered for this user.
    """
    if service_on(key):
        return True
    if user_id:
        from apps.core.permissions import is_main_admin

        try:
            return bool(is_main_admin(str(user_id), platform))
        except Exception:  # pragma: no cover - permissions lookup is defensive
            return False
    return False


def set_service(key: str, *, enabled: bool, updated_by: str = "") -> bool:
    """Turn one per-service switch on or off.

    Args:
        key: One of :data:`SERVICE_KEYS`.
        enabled: ``True`` shows the service, ``False`` hides it.
        updated_by: Owner id making the change.

    Returns:
        The new visibility state.

    Raises:
        KeyError: If ``key`` is not a known service switch.
    """
    if key not in DEFAULTS:
        raise KeyError(f"Unknown service switch: {key}")
    set_value(key, "on" if enabled else "off", updated_by=updated_by)
    return service_on(key)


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
    "AI_KEY",
    "BOT_ENABLED_KEY",
    "DEFAULT_MAINTENANCE_MESSAGE",
    "DEFAULTS",
    "FILES_KEY",
    "MAINTENANCE_KEY",
    "MAINTENANCE_MESSAGE_KEY",
    "PAYMENTS_KEY",
    "SALES_KEY",
    "SERVICE_KEYS",
    "bot_enabled",
    "get",
    "is_on",
    "maintenance_enabled",
    "maintenance_message",
    "sales_open",
    "service_on",
    "service_visible",
    "set_maintenance",
    "set_sales",
    "set_service",
    "set_value",
    "snapshot",
    "truthy",
]

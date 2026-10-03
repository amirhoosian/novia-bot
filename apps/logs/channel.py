"""The Telegram log channel: live configuration and message dispatch.

Three responsibilities:

* **configuration** — the ``log_channel`` section of
  :class:`~apps.core.models.SystemConfig` (``ENABLE_CHANNEL_LOGS`` /
  ``LOG_CHANNEL_ID`` are the environment fallback), so the SuperAdmin can
  flip the channel from the Mini App or by forwarding a channel post to the
  bot — no ``.env`` edit, no restart;
* **dispatch** — mirroring :class:`~apps.logs.models.EventLog` rows into the
  channel, and the inline approval card for a pending card top-up;
* **settlement edits** — rewriting that card to ``✅ تایید شد …`` /
  ``❌ رد شد …`` once an admin decides (from the channel or from a PM).

Everything here is best-effort: a bot without posting rights must degrade to
a warning log + a ``channel_error`` event, never to a broken user flow.
"""

from __future__ import annotations

import logging
import os
import re

logger = logging.getLogger(__name__)

#: SystemConfig section holding the log-channel settings.
LOG_CHANNEL_KEY = "log_channel"

#: Shape of the section (a database row merges over these).
LOG_CHANNEL_DEFAULTS: dict[str, object] = {
    "enabled": False,
    "channel_id": "",
}

#: Channel ids: numeric (``-100123456789``) or an ``@username`` handle.
CHANNEL_ID_RE = re.compile(r"^-?\d{5,24}$|^@[A-Za-z][A-Za-z0-9_]{4,31}$")

#: Values that count as "on" (the strict set ``PAYMENT_SANDBOX`` uses).
_TRUTHY = {"1", "true", "yes", "on"}

#: Severity prefix shown on the channel copy of an event.
_SEVERITY_PREFIX = {
    "warning": "⚠️ ",
    "alert": "🚨 ",
}


def _as_bool(value: object) -> bool:
    """Coerce a JSON/env value to a strict boolean (``"false"`` is off)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def settings() -> dict[str, object]:
    """Return the effective log-channel configuration.

    Precedence is **database → environment → default**, exactly like the
    gateway section: an explicit row wins (an empty ``channel_id`` there
    means "cleared on purpose"), otherwise ``ENABLE_CHANNEL_LOGS`` and
    ``LOG_CHANNEL_ID`` apply, otherwise the channel is off.

    Returns:
        ``{"enabled": bool, "channel_id": str}`` — reads never raise.
    """
    values: dict[str, object] = {
        "enabled": os.getenv("ENABLE_CHANNEL_LOGS", "false").strip().lower() in _TRUTHY,
        "channel_id": os.getenv("LOG_CHANNEL_ID", "").strip(),
    }
    try:
        from apps.core.models import SystemConfig

        row = SystemConfig.get_section(LOG_CHANNEL_KEY)
    except Exception as exc:  # pragma: no cover - get_section already guards
        logger.warning("SystemConfig log_channel unreadable (%s); using environment", exc)
        row = None
    if row is not None:
        for key in LOG_CHANNEL_DEFAULTS:
            if key in row:
                values[key] = row[key]
    values["enabled"] = _as_bool(values["enabled"])
    values["channel_id"] = str(values["channel_id"] or "").strip()
    return values


def is_active() -> bool:
    """Return whether channel dispatch may send right now."""
    current = settings()
    return bool(current["enabled"]) and bool(str(current["channel_id"]).strip())


def set_settings(values: dict, *, updated_by: str = "") -> dict[str, object]:
    """Persist the log-channel section (partial updates merge into the row).

    Args:
        values: Any of ``enabled`` / ``channel_id``.
        updated_by: Admin id recorded as the author.

    Returns:
        The stored section as it now stands.

    Raises:
        ConfigError: On unknown keys or a malformed channel id.
    """
    from apps.core.models import SystemConfig
    from apps.core.system_config import ConfigError

    unknown = set(values) - set(LOG_CHANNEL_DEFAULTS)
    if unknown:
        raise ConfigError(f"تنظیم ناشناخته: {', '.join(sorted(unknown))}")
    merged = dict(SystemConfig.get_section(LOG_CHANNEL_KEY) or {})
    for key, value in values.items():
        merged[key] = value
    if "enabled" in merged:
        merged["enabled"] = _as_bool(merged["enabled"])
    if "channel_id" in merged:
        channel_id = str(merged["channel_id"] or "").strip()[:64]
        if channel_id and not CHANNEL_ID_RE.match(channel_id):
            raise ConfigError("شناسه کانال نامعتبر است (مثال: ‎-100123456789 یا @mychannel).")
        merged["channel_id"] = channel_id
    SystemConfig.set_section(LOG_CHANNEL_KEY, merged, updated_by=updated_by)
    logger.info(
        "SystemConfig log_channel updated by %s (enabled=%s, channel=%s)",
        updated_by or "system",
        merged.get("enabled"),
        merged.get("channel_id"),
    )
    return merged


def _platform() -> str:
    """Return the platform whose connector delivers channel messages."""
    from apps.core.permissions import default_platform

    return default_platform()


def _connector():
    """Return the platform connector (never raises here)."""
    from apps.platforms.registry import get_connector

    return get_connector(_platform())


def record_channel_error(exc: BaseException, context: dict | None = None) -> None:
    """Log a channel failure as a ``channel_error`` event (never dispatched).

    This is how a missing posting/admin permission becomes visible without
    the recursion a dispatched error message would cause.

    Args:
        exc: The connector error.
        context: Extra machine context (event id, top-up id, action …).
    """
    from .services import EventLogService

    detail = {"error": str(exc)[:300]}
    detail.update(context or {})
    EventLogService.record(
        event="channel_error",
        summary=f"📣 ارسال پیام کانال ناموفق بود: {str(exc)[:160]}",
        severity="warning",
        detail=detail,
        dispatch=False,
    )


def _send(text: str, buttons: list[tuple[str, str]] | None = None) -> str:
    """Send one message to the configured channel.

    Args:
        text: Message body.
        buttons: Optional ``[(label, callback_data), ...]`` inline row.

    Returns:
        The new ``message_id`` as a string, or ``""`` when nothing was sent.
    """
    current = settings()
    if not (current["enabled"] and str(current["channel_id"]).strip()):
        return ""
    channel_id = str(current["channel_id"])
    try:
        connector = _connector()
        if buttons:
            result = connector.send_inline_keyboard(channel_id, text, buttons)
        else:
            result = connector.send_message(channel_id, text)
        message_id = ""
        if isinstance(result, dict):
            message_id = str(result.get("message_id") or "")
        return message_id
    except Exception as exc:  # no rights / bot not in the chat / transport down
        logger.warning("Log channel send failed: %s", exc)
        record_channel_error(exc, {"action": "send"})
        return ""


def send_event(row) -> bool:
    """Mirror one :class:`~apps.logs.models.EventLog` row to the channel.

    Args:
        row: The recorded event.

    Returns:
        ``True`` when the message left the process; ``False`` when the
        channel is off or the send failed.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["LOGS"] or not is_active():
        return False
    prefix = _SEVERITY_PREFIX.get(str(row.severity), "")
    message_id = _send(f"{prefix}{row.summary}")
    if not message_id:
        return False
    try:
        row.dispatched = True
        row.save(update_fields=["dispatched"])
    except Exception:  # pragma: no cover - row went away mid-flight
        logger.debug("Could not mark event %s dispatched", row.pk, exc_info=True)
    return True


def approval_text(topup) -> str:
    """Return the channel body for a pending card top-up receipt.

    Args:
        topup: The :class:`~apps.payments.models.TopUp` awaiting a decision.

    Returns:
        The Persian summary (user, amount, reference id).
    """
    return (
        "🔔 درخواست شارژ کیف پول\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"کاربر: {topup.username or '—'} ({topup.user_id})\n"
        f"مبلغ: {int(topup.amount):,} ریال\n"
        f"شناسه: #{topup.pk}"
    )


def decision_buttons(topup_id: int) -> list[tuple[str, str]]:
    """Build the channel's inline approve/reject buttons for a top-up.

    Same ``callback_data`` family as the PM buttons (``top:ok:`` /
    ``top:no:``), so the RBAC + idempotency path is shared; only the labels
    match the mission's wording.

    Args:
        topup_id: The :class:`~apps.payments.models.TopUp` id.

    Returns:
        ``[(label, callback_data), ...]``.
    """
    from apps.payments.topup import APPROVE_PREFIX, REJECT_PREFIX

    return [
        ("✅ تایید و شارژ", f"{APPROVE_PREFIX}{topup_id}"),
        ("❌ رد درخواست", f"{REJECT_PREFIX}{topup_id}"),
    ]


def decided_text(topup, *, approved: bool, reviewer: str) -> str:
    """Return the settlement footer appended to the channel message.

    Args:
        topup: The settled :class:`~apps.payments.models.TopUp`.
        approved: ``True`` for an approval, ``False`` for a rejection.
        reviewer: Admin id who pressed the button.

    Returns:
        The Persian footer line.
    """
    verb = "✅ تایید شد" if approved else "❌ رد شد"
    return f"{verb} توسط {reviewer}"


def send_topup_approval(topup) -> str:
    """Post the inline approval card for a pending receipt to the channel.

    Args:
        topup: The :class:`~apps.payments.models.TopUp` whose receipt arrived.

    Returns:
        The channel ``message_id`` (``""`` when the channel is off or the
        send failed — the caller then simply stores nothing).
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["LOGS"] or not is_active():
        return ""
    return _send(approval_text(topup), buttons=decision_buttons(topup.pk))


def update_topup_decision(topup, *, approved: bool, reviewer: str) -> None:
    """Rewrite the channel card to show the settled state and drop the buttons.

    Args:
        topup: The decided :class:`~apps.payments.models.TopUp` — it must
            carry ``channel_message_id`` (set when the card was posted).
        approved: ``True`` for an approval, ``False`` for a rejection.
        reviewer: Admin id who decided.
    """
    message_id = str(getattr(topup, "channel_message_id", "") or "")
    current = settings()
    channel_id = str(current.get("channel_id") or "")
    if not (current.get("enabled") and channel_id and message_id):
        return
    text = f"{approval_text(topup)}\n\n{decided_text(topup, approved=approved, reviewer=reviewer)}"
    try:
        _connector().edit_message_text(
            channel_id,
            int(message_id),
            text,
            markup={"inline_keyboard": []},
        )
    except Exception as exc:  # pragma: no cover - a stale edit must not break settlement
        logger.warning("Could not update the channel decision card: %s", exc)
        record_channel_error(
            exc,
            {"action": "decide", "topup_id": topup.pk, "approved": bool(approved)},
        )


__all__ = [
    "CHANNEL_ID_RE",
    "LOG_CHANNEL_DEFAULTS",
    "LOG_CHANNEL_KEY",
    "approval_text",
    "decision_buttons",
    "decided_text",
    "is_active",
    "record_channel_error",
    "send_event",
    "send_topup_approval",
    "set_settings",
    "settings",
    "update_topup_decision",
]

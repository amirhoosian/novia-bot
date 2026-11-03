"""Approval buttons (``[✅ تایید] [❌ رد]``) wiring.

Registered on import so the bridge webhook can route inline presses here.
"""

from __future__ import annotations

import logging

from apps.bridge.callbacks import register_callback
from apps.platforms.registry import get_connector

from .executors import get_executor
from .models import PendingApproval
from .services import AdminService

logger = logging.getLogger(__name__)

#: callback_data prefixes
APPROVE_PREFIX = "appr:ok:"
REJECT_PREFIX = "appr:no:"


def _send(platform: str, chat_id: str, text: str) -> None:
    """Send a message through the platform connector (errors are logged)."""
    try:
        get_connector(platform).send_message(chat_id, text)
    except Exception:  # pragma: no cover - network errors must not break the callback
        logger.exception("Could not send admin reply to %s", chat_id)


def _ack(platform: str, callback_query_id: str, text: str) -> None:
    """Acknowledge the button press with a toast."""
    try:
        get_connector(platform).answer_callback_query(callback_query_id, text)
    except Exception:  # pragma: no cover
        logger.exception("Could not answer callback query")


def handle_approval_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
) -> None:
    """Approve or reject a pending request coming from an inline button.

    Args:
        platform: Platform name.
        callback_data: ``appr:ok:<id>`` or ``appr:no:<id>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the admin who pressed the button.
        chat_id: Chat the button belongs to.
    """
    approved = callback_data.startswith(APPROVE_PREFIX)
    try:
        approval_id = int(callback_data.rsplit(":", 1)[-1])
    except (TypeError, ValueError):
        _send(platform, chat_id, "❌ داده دکمه نامعتبر است.")
        _ack(platform, callback_query_id, "داده دکمه نامعتبر است.")
        return

    approval = PendingApproval.objects.filter(pk=approval_id).first()
    executor = get_executor(approval.action) if approval else None
    result = AdminService.decide(
        approval_id=approval_id,
        approved=approved,
        decided_by=user_id,
        executor=executor,
        platform=platform,
    )
    _ack(
        platform,
        callback_query_id,
        result[:200],
    )
    _send(platform, chat_id, result)

    # Tell the sub-admin who asked for the action.
    if approval is not None and approval.requested_by and approval.requested_by != user_id:
        _send(
            platform,
            approval.requested_by,
            (
                f"ℹ️ درخواست شما ({approval.get_action_display()}) "
                f"{'تایید' if approved else 'رد'} شد."
            ),
        )


def register() -> None:
    """Register the approval callback handler (idempotent)."""
    register_callback(APPROVE_PREFIX, handle_approval_callback)
    register_callback(REJECT_PREFIX, handle_approval_callback)

    # Native inline glass-button panel for ``/admin`` (``adm:`` prefix).
    from . import panel  # noqa: PLC0415

    panel.register()


register()

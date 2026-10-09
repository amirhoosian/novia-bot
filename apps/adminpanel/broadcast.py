"""Owner/Admin broadcast (پیام همگانی) — one text or media to every user.

The **same** service backs the Telegram admin panel, the ``/admin_broadcast``
command and the WebApp endpoint, so all three surfaces cannot drift. Every run
is audited through :func:`apps.adminpanel.restrictions.audit`.

Recipients are the union of everyone the bot has ever touched (wallet,
subscriptions, payments, chat history and file operations) — a user who only
ever chatted is still reachable.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: How many recipients one broadcast may touch (a runaway loop guard).
MAX_RECIPIENTS = 20000

#: Prefix added to a broadcast body.
PREFIX = "📣 "


def recipients(platform: str = "") -> list[str]:
    """Return every known user id of this bot, newest source union.

    Args:
        platform: Restrict to one platform; empty unions across all.

    Returns:
        Sorted unique user ids.
    """
    found: set[str] = set()

    def _collect(queryset, *fields: str) -> None:
        for row in queryset.values_list(*fields):
            for value in row:
                if value:
                    found.add(str(value))

    if platform:
        # Platform-specific queries
        try:
            from apps.chat.models import ChatMessage

            _collect(ChatMessage.objects.filter(platform=platform), "platform_user_id")
        except Exception:  # pragma: no cover - table missing mid-migrate
            logger.debug("Could not read chat recipients", exc_info=True)

        for module, model in (
            ("apps.files.models", "ProcessedFile"),
            ("apps.wallet.models", "Wallet"),
            ("apps.payments.models", "Payment"),
            ("apps.subscriptions.models", "Subscription"),
        ):
            try:
                import importlib

                model_cls = getattr(importlib.import_module(module), model)
                _collect(model_cls.objects.filter(platform=platform), "user_id")
            except Exception:  # pragma: no cover - table missing mid-migrate
                logger.debug("Could not read %s recipients", model, exc_info=True)
    else:
        # Cross-platform union (legacy behavior)
        try:
            from apps.chat.models import ChatMessage

            _collect(ChatMessage.objects.all(), "platform_user_id")
        except Exception:  # pragma: no cover - table missing mid-migrate
            logger.debug("Could not read chat recipients", exc_info=True)

        for module, model in (
            ("apps.files.models", "ProcessedFile"),
            ("apps.wallet.models", "Wallet"),
            ("apps.payments.models", "Payment"),
            ("apps.subscriptions.models", "Subscription"),
        ):
            try:
                import importlib

                rows = getattr(importlib.import_module(module), model).objects.all()
                _collect(rows, "user_id")
            except Exception:  # pragma: no cover - table missing mid-migrate
                logger.debug("Could not read %s recipients", model, exc_info=True)

    return sorted(found)


def broadcast(
    *,
    platform: str,
    text: str,
    admin_id: str = "",
    document: tuple[str, bytes] | None = None,
) -> tuple[int, int]:
    """Send one message to every known user.

    Args:
        platform: Platform to send through.
        text: The body (an empty body is refused).
        admin_id: The admin performing the broadcast (excluded, and audited).
        document: Optional ``(filename, bytes)`` to send as a document.

    Returns:
        ``(sent, failed)`` counts.
    """
    body = (text or "").strip()
    if not body and document is None:
        return 0, 0

    from apps.platforms.registry import get_connector

    try:
        connector = get_connector(platform)
    except Exception:  # pragma: no cover - platform not registered
        logger.exception("Broadcast could not resolve the connector")
        return 0, 0

    targets = [uid for uid in recipients(platform=platform) if str(uid) != str(admin_id)][
        :MAX_RECIPIENTS
    ]
    sent = failed = 0
    for uid in targets:
        try:
            if document is not None:
                name, data = document
                send = getattr(connector, "send_document", None)
                if send is None:
                    raise RuntimeError("the platform cannot send documents")
                send(uid, data, filename=name, caption=body or None)
            else:
                connector.send_message(uid, f"{PREFIX}{body}")
            sent += 1
        except Exception:
            failed += 1

    _audit(
        admin_id=str(admin_id or "-"),
        platform=platform,
        sent=sent,
        failed=failed,
        body=body[:120],
        has_document=document is not None,
    )
    return sent, failed


def _audit(
    *,
    admin_id: str,
    platform: str,
    sent: int,
    failed: int,
    body: str,
    has_document: bool,
) -> None:
    """Record the broadcast in the admin audit log (best effort).

    Args:
        admin_id: Admin who broadcast.
        platform: Platform used.
        sent: Successful deliveries.
        failed: Failed deliveries.
        body: Truncated body, for the audit trail.
        has_document: Whether media was attached.
    """
    try:
        from apps.adminpanel.restrictions import audit

        audit(
            notify=True,
            admin_id=admin_id or "-",
            platform=platform,
            action="broadcast",
            target_id="-",
            reason=(body or "پیام همگانی")[:200],
            detail={"sent": sent, "failed": failed, "document": has_document},
        )
    except Exception:  # pragma: no cover - auditing must never break a send
        logger.debug("Could not record the broadcast audit row", exc_info=True)


__all__ = ["MAX_RECIPIENTS", "PREFIX", "broadcast", "recipients"]

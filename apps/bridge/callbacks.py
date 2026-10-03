"""Inline-keyboard callback registry.

Callbacks are the mechanism behind the admin approval flow
(``[✅ تایید] [❌ رد]``) and any other inline button. Handlers register a
prefix with :func:`register_callback` and are dispatched by
:func:`dispatch_callback`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

#: prefix -> handler
_CALLBACKS: dict[str, Callable[..., None]] = {}


def _accepts_message_id(handler: Callable[..., None]) -> bool:
    """Return whether a callback handler accepts ``message_id``.

    Args:
        handler: The registered callback handler.

    Returns:
        ``True`` when the handler declares a ``message_id`` parameter.
    """
    import inspect

    try:
        return "message_id" in inspect.signature(handler).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins
        return False


def register_callback(prefix: str, handler: Callable[..., None]) -> None:
    """Register a callback handler for a ``callback_data`` prefix.

    Args:
        prefix: Prefix to match, e.g. ``appr:``.
        handler: Callable accepting the same kwargs as :func:`dispatch_callback`.
    """
    _CALLBACKS[prefix] = handler


def dispatch_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> bool:
    """Dispatch a callback press to the matching registered handler.

    Args:
        platform: Platform name.
        callback_data: Raw ``callback_data`` string.
        callback_query_id: Id used to acknowledge the press.
        user_id: Id of the user who pressed the button.
        chat_id: Chat the button belongs to.
        message_id: Id of the message carrying the button, when known. Handlers
            that accept it use it to edit the message in place.

    Returns:
        ``True`` when a handler ran, ``False`` when nothing matched.
    """
    for prefix, handler in _CALLBACKS.items():
        if callback_data.startswith(prefix):
            try:
                kwargs = {
                    "platform": platform,
                    "callback_data": callback_data,
                    "callback_query_id": callback_query_id,
                    "user_id": user_id,
                    "chat_id": chat_id,
                }
                # Only forward message_id to handlers that accept it.
                if _accepts_message_id(handler):
                    kwargs["message_id"] = message_id
                handler(**kwargs)
            except Exception as exc:  # pragma: no cover - a bad press must not 500 the webhook
                logger.exception("Callback handler %s failed", prefix)
                from apps.core.errors import record_error

                record_error(
                    source="callback",
                    endpoint=prefix,
                    exc=exc,
                    user_id=str(user_id),
                    platform=platform,
                    context={
                        "callback_data": str(callback_data)[:200],
                        "chat_id": str(chat_id),
                    },
                )
            return True
    logger.info("No callback handler for %r", callback_data)
    return False

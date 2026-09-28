"""Backwards-compatible subscription guard used by command handlers.

The real logic now lives in :mod:`apps.subscriptions.services`; this module keeps
the ``@requires_subscription`` decorator API stable for the command layer.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)

#: Old plan codes kept so existing decorators/imports keep working.
LEGACY_PLAN_ALIASES = {
    "free": "free",
    "basic": "pro",
    "pro": "premium",
    "yearly": "premium",
}


def requires_subscription(min_plan: str = "pro") -> Callable:
    """Require an active subscription of at least ``min_plan``.

    Args:
        min_plan: Minimum plan code (``free`` is never sufficient, matching the
            original behaviour).

    Returns:
        A decorator that wraps a command handler method.
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(self: CommandHandler, chat_id: str, user_id: str, command: str = "") -> None:
            from apps.subscriptions.models import Plan
            from apps.subscriptions.services import SubscriptionService

            required = LEGACY_PLAN_ALIASES.get(str(min_plan), str(min_plan))
            subscription = SubscriptionService.current(user_id=user_id, platform=self.platform_name)
            required_price = (
                Plan.objects.filter(code=required).values_list("price", flat=True).first()
            )
            threshold = int(required_price or 0)
            has = int(subscription.plan.price) if subscription and subscription.plan else 0

            if subscription is None or has < threshold:
                plan = Plan.objects.filter(code=required).first()
                title = plan.title if plan else required
                self.send_message(
                    chat_id,
                    f"🔔 این قابلیت برای کاربران اشتراک «{title}» فعال است.\n\n"
                    "برای مشاهده پلن‌ها: /plans\n"
                    "برای خرید: /subscribe",
                )
                logger.info(
                    "Subscription check failed for %s:%s (required %s)",
                    self.platform_name,
                    user_id,
                    required,
                )
                return None
            return func(self, chat_id, user_id, command)

        return wrapper

    return decorator

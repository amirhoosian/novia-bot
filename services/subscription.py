"""Subscription decorator for gating paid features.

Usage:
    @requires_subscription(plan=SubscriptionPlan.BASIC)
    def handle_premium_command(self, chat_id, user_id, command):
        ...

The decorator checks if the user has an active subscription of the required plan
or higher. If not, sends an "upgrade" message and returns early.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable

from apps.chat.models import Subscription, SubscriptionPlan

logger = logging.getLogger(__name__)


def requires_subscription(
    min_plan: SubscriptionPlan = SubscriptionPlan.BASIC,
) -> Callable:
    """Decorator to require a minimum subscription plan for a command handler.

    Args:
        min_plan: Minimum plan required (BASIC, PRO, YEARLY). FREE is never sufficient.

    Returns:
        A decorator that wraps the handler method.
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(self, chat_id: str, user_id: str, command: str = "") -> None:
            # Get user's subscription
            try:
                sub = Subscription.objects.get(
                    platform=self.platform_name,
                    platform_user_id=user_id,
                )
            except Subscription.DoesNotExist:
                sub = None

            # Check if subscription is active and meets minimum plan
            plan_hierarchy = {
                SubscriptionPlan.FREE: 0,
                SubscriptionPlan.BASIC: 1,
                SubscriptionPlan.PRO: 2,
                SubscriptionPlan.YEARLY: 3,
            }

            user_level = plan_hierarchy.get(sub.plan if sub else SubscriptionPlan.FREE, 0)
            required_level = plan_hierarchy.get(min_plan, 1)

            if not sub or not sub.is_active or sub.is_expired or user_level < required_level:
                # Send upgrade message
                upgrade_msg = (
                    f"🔒 This feature requires a **{min_plan.label}** subscription or higher.\n\n"
                    "Use /subscribe to see available plans."
                )
                self.send_message(chat_id, upgrade_msg)
                logger.info(
                    f"Subscription check failed for {self.platform_name}:{user_id} "
                    f"(required: {min_plan}, has: {sub.plan if sub else 'none'})"
                )
                return

            return func(self, chat_id, user_id, command)

        return wrapper

    return decorator

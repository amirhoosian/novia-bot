"""Django app configuration for the billing engine."""

from __future__ import annotations

from django.apps import AppConfig


class BillingConfig(AppConfig):
    """The commercial billing app (plan API, coupons, quotas)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.billing"
    label = "billing"
    verbose_name = "صورتحساب"

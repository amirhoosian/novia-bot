"""Django app configuration for the operational event log."""

from __future__ import annotations

from django.apps import AppConfig


class LogsConfig(AppConfig):
    """The event log (user lifecycle, usage, financial audit, channel dispatch)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.logs"
    label = "logs"
    verbose_name = "لاگ رویدادها"

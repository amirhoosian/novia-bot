"""Django app configuration for the AI gateway (key rotation + admin CRUD)."""

from __future__ import annotations

from django.apps import AppConfig


class AiConfig(AppConfig):
    """The AI gateway (rotating provider keys for /ask, /summarize, /translate)."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ai"
    label = "ai"
    verbose_name = "گیت‌وی هوش مصنوعی"

# apps/core/apps.py
from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"

    def ready(self) -> None:
        """Register the deployment sanity checks and pool HTTP connections.

        The pooling runs first because every outbound call (Telegram, Bale,
        payments) otherwise rebuilds a TLS connection from scratch — see
        :mod:`apps.core.http_pool`. The error monitor subscribes to Django's
        uncaught-exception signal (no-op while ``ERROR_MONITOR`` is off).
        """
        from . import checks, errors, http_pool  # noqa: F401  (checks: side effects only)

        http_pool.install()
        errors.connect_signals()

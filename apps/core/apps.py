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
        :mod:`apps.core.http_pool`.
        """
        from . import checks, http_pool  # noqa: F401  (checks: side effects only)

        http_pool.install()

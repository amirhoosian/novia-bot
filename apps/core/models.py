"""Models that hold the bot's own configuration (switches, not user data)."""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class BotSetting(models.Model):
    """One persistent key/value switch owned by the SuperAdmin.

    Environment variables describe *how the process starts*; this table
    describes *how the bot behaves right now* — the global maintenance kill
    switch, the maintenance notice and the sales window all have to be
    flippable from inside Telegram without touching ``.env`` or restarting
    gunicorn.

    Attributes:
        key: Machine name of the switch (unique).
        value: Raw value; booleans are stored as ``on`` / ``off``.
        updated_by: Id of the admin who last changed it (``system`` for seeds).
        updated_at: Timestamp of the last change.
    """

    key = models.CharField(max_length=64, unique=True, db_index=True)
    value = models.TextField(blank=True, default="")
    updated_by = models.CharField(max_length=191, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bot_settings"
        ordering = ("key",)

    def __str__(self) -> str:
        return f"{self.key}={self.value}"

    @property
    def is_on(self) -> bool:
        """Whether the stored value means "enabled" (strict boolean parsing)."""
        from apps.core.bot_settings import truthy

        return truthy(self.value)

    @staticmethod
    def set(key: str, value: str, *, updated_by: str = "") -> BotSetting:
        """Create or update a switch in one round trip.

        Args:
            key: Machine name of the switch.
            value: New raw value.
            updated_by: Admin id recorded as the author.

        Returns:
            The stored row.
        """
        setting, created = BotSetting.objects.get_or_create(
            key=key, defaults={"value": value, "updated_by": str(updated_by)}
        )
        if not created and (setting.value != value or setting.updated_by != str(updated_by)):
            setting.value = value
            setting.updated_by = str(updated_by)
            setting.updated_at = timezone.now()
            setting.save(update_fields=["value", "updated_by", "updated_at"])
        return setting


class SystemConfig(models.Model):
    """A structured configuration section owned by the SuperAdmin.

    ``BotSetting`` holds flat ``on``/``off`` switches; this table holds the
    *structured* runtime settings that used to live only in ``.env`` — payment
    gateway credentials and the global service quotas — so they can be changed
    from the Mini App without touching the environment or restarting gunicorn.

    Sections are validated by :mod:`apps.core.system_config` before they land
    here; the model itself stays dumb.

    Attributes:
        key: Section name (``payment_gateway``, ``service_limits``).
        value: The structured payload (JSON object).
        updated_by: Id of the admin who last changed it.
        updated_at: Timestamp of the last change.
    """

    key = models.SlugField(max_length=64, unique=True, db_index=True)
    value = models.JSONField(default=dict, blank=True)
    updated_by = models.CharField(max_length=191, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "system_config"
        ordering = ("key",)

    def __str__(self) -> str:
        return f"{self.key} ({len(self.value)} keys)"

    @staticmethod
    def get_section(key: str) -> dict | None:
        """Return one section, or ``None`` when it was never set.

        A missing/unreadable table also returns ``None``: callers fall back
        to the documented defaults (same fail-open rule as ``BotSetting``).

        Args:
            key: Section name.

        Returns:
            A copy of the stored JSON object, or ``None``.
        """
        try:
            row = SystemConfig.objects.filter(key=key).first()
        except Exception as exc:  # table missing/migrating — degrade, never raise
            import logging

            logging.getLogger(__name__).warning("SystemConfig %s unreadable: %s", key, exc)
            return None
        if row is None:
            return None
        return dict(row.value) if isinstance(row.value, dict) else {}

    @staticmethod
    def set_section(key: str, value: dict, *, updated_by: str = "") -> SystemConfig:
        """Create or replace one section in a single round trip.

        Args:
            key: Section name.
            value: Structured payload to store.
            updated_by: Admin id recorded as the author.

        Returns:
            The stored row.
        """
        row, _ = SystemConfig.objects.get_or_create(
            key=key, defaults={"value": value, "updated_by": str(updated_by)}
        )
        if row.value != value or row.updated_by != str(updated_by):
            row.value = value
            row.updated_by = str(updated_by)
            row.save(update_fields=["value", "updated_by", "updated_at"])
        return row


class SystemErrorLog(models.Model):
    """One uncaught runtime exception captured by the error monitor.

    Written by :mod:`apps.core.errors` (Django middleware, the
    ``got_request_exception`` signal, and the bot's own command/callback
    routers), so "what broke, where, and when" survives the log stream and
    the owner can ask for it with ``/health_errors``.

    Attributes:
        created_at: When it happened.
        trace_id: Per-request correlation id (middleware-generated).
        severity: ``warning`` / ``error`` / ``critical``.
        source: Which interceptor caught it (``http``, ``command``, …).
        endpoint: Request path or command/callback name.
        exc_type: Exception class name (``RuntimeError``, ``DBError``, …).
        message: First line of the exception, truncated.
        traceback: Formatted traceback (truncated), when one was active.
        user_id: Actor id, when known.
        context: Extra machine context (command text, chat id, …).
    """

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    trace_id = models.CharField(max_length=32, blank=True, default="", db_index=True)
    severity = models.CharField(max_length=16, default="error", db_index=True)
    source = models.CharField(max_length=20, db_index=True)
    endpoint = models.CharField(max_length=255, blank=True, default="")
    exc_type = models.CharField(max_length=100, blank=True, default="", db_index=True)
    message = models.CharField(max_length=500, blank=True, default="")
    traceback = models.TextField(blank=True, default="")
    user_id = models.CharField(max_length=191, blank=True, default="")
    context = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "system_error_log"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["exc_type", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.exc_type or self.severity} @ {self.endpoint or '-'} ({self.trace_id})"

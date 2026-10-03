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

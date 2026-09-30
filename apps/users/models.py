"""Telegram user profiles.

Until now the bot only stored ``platform_user_id`` from updates, so the admin
panel had no name, username or join date to show. This model captures the
``from`` block of every Telegram update that passes through the webhook.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class UserProfile(models.Model):
    """What we know about one person, per platform."""

    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    username = models.CharField(max_length=128, blank=True, db_index=True)
    first_name = models.CharField(max_length=128, blank=True)
    last_name = models.CharField(max_length=128, blank=True)
    language_code = models.CharField(max_length=16, blank=True)
    is_premium = models.BooleanField(default=False)
    is_banned = models.BooleanField(default=False)
    ban_reason = models.CharField(max_length=255, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "user_profiles"
        unique_together = (("platform", "user_id"),)
        ordering = ("-last_seen_at",)
        indexes = [
            models.Index(fields=["username"]),
            models.Index(fields=["first_name"]),
        ]

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} (@{self.username or '—'})"

    @property
    def display_name(self) -> str:
        """A human label for this user (name, then @username, then id)."""
        full = " ".join(p for p in (self.first_name, self.last_name) if p).strip()
        return full or (f"@{self.username}" if self.username else f"#{self.user_id}")

    def touch(self, *, when=None) -> None:
        """Record that we have just seen this user.

        Args:
            when: Timestamp to store; defaults to now.
        """
        self.last_seen_at = when or timezone.now()
        self.save(update_fields=["last_seen_at"])

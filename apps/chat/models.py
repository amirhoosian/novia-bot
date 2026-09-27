"""Chat and subscription models for the student AI bot."""

from django.db import models
from django.utils import timezone


class ChatMessage(models.Model):
    """A single message in a user's chat history with the AI bot.

    Identified by platform + platform_user_id (no dependency on accounts.User).
    """

    platform = models.CharField(max_length=50, db_index=True)
    platform_user_id = models.CharField(max_length=191, db_index=True)
    role = models.CharField(
        max_length=20,
        choices=[
            ("system", "System"),
            ("user", "User"),
            ("assistant", "Assistant"),
        ],
    )
    content = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "chat_messages"
        ordering = ("created_at",)
        indexes = [
            models.Index(fields=["platform", "platform_user_id", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.platform}:{self.platform_user_id} [{self.role}] {self.content[:40]}"


class SubscriptionPlan(models.TextChoices):
    FREE = "free", "Free"
    BASIC = "basic", "Basic (Monthly)"
    PRO = "pro", "Pro (Monthly)"
    YEARLY = "yearly", "Pro (Yearly)"


class Subscription(models.Model):
    """User subscription status — stub for future payment integration."""

    platform = models.CharField(max_length=50, db_index=True)
    platform_user_id = models.CharField(max_length=191, db_index=True)
    plan = models.CharField(
        max_length=20, choices=SubscriptionPlan.choices, default=SubscriptionPlan.FREE
    )
    started_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions"
        unique_together = (("platform", "platform_user_id"),)
        indexes = [
            models.Index(fields=["platform", "platform_user_id", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.platform}:{self.platform_user_id} [{self.plan}] active={self.is_active}"

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return timezone.now() >= self.expires_at

    def deactivate(self) -> None:
        self.is_active = False
        self.save(update_fields=["is_active", "updated_at"])

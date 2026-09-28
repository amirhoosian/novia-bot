"""Chat history models for the student AI bot.

Subscriptions now live in :mod:`apps.subscriptions` (Plan / Subscription /
Discount / Exemption).
"""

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

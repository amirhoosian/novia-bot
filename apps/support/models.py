"""Models for the support (user ↔ admin) ticket flow."""

from __future__ import annotations

from django.db import models


class SupportTicket(models.Model):
    """One message a user sent to support, plus the admin's answer.

    The row is the whole conversation: the bot never needs a chat history to
    tell the user "your message arrived" or to show them the answer later from
    ``📋 تیکت‌های من``.

    Attributes:
        user_id: Platform id of the user who wrote in.
        platform: Platform the message came from.
        username: Telegram/Bale username without the ``@`` (may be empty).
        first_name: Display name of the writer.
        message: The text they sent.
        created_at: When it arrived.
        status: ``open`` → ``replied`` → ``closed``.
        admin_reply: The answer, once sent.
        replied_at: When the answer was delivered.
        replied_by: Id of the admin who answered.
    """

    class Status(models.TextChoices):
        OPEN = "open", "در انتظار پاسخ"
        REPLIED = "replied", "پاسخ‌داده‌شده"
        CLOSED = "closed", "بسته‌شده"

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    username = models.CharField(max_length=100, blank=True)
    first_name = models.CharField(max_length=100, blank=True)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    admin_reply = models.TextField(blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.CharField(max_length=191, blank=True)
    #: The admin this ticket is addressed to (targeted routing). Empty means
    #: the owner, which is the default: every ticket lands with the owner.
    assigned_to = models.CharField(max_length=191, blank=True, db_index=True)

    class Meta:
        db_table = "support_tickets"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["platform", "user_id", "-created_at"])]

    @property
    def writer(self) -> str:
        """Human-readable identity of the user who wrote in."""
        name = self.first_name or self.username or self.user_id
        if self.username and self.first_name:
            return f"{self.first_name} (@{self.username})"
        return str(name)

    @property
    def status_label(self) -> str:
        """Persian status for lists and panels."""
        return self.get_status_display()

    def __str__(self) -> str:
        return f"#{self.pk} {self.writer} ({self.status})"


class PendingComposer(models.Model):
    """What the next plain message of one person means (DB-backed).

    The support flow is a two-step conversation: the user taps ``📩 پشتیبانی``
    (their next text becomes a ticket) or an admin taps ``[💬 پاسخ]`` (their
    next text becomes the answer). That "next text" marker used to live in a
    process-global dict, which silently **lost the admin's answer**: gunicorn
    runs several workers, so the button press was armed in one process while
    the typed answer arrived in another, where the state was unknown and the
    message fell through as ordinary chat.

    Persisting the marker makes the state machine shared by every worker, so
    ``💬 پاسخ`` reaches the user reliably.

    Attributes:
        platform: Platform the press arrived on.
        user_id: Id of the composing person.
        state: ``message`` (user) or ``reply:<ticket id>`` (admin).
        created_at: When the marker was armed (old rows are pruned).
    """

    platform = models.CharField(max_length=50, db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    state = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "support_pending_composer"
        unique_together = (("platform", "user_id"),)

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} → {self.state}"

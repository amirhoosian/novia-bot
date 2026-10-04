from django.conf import settings
from django.db import models
from django.utils import timezone


class TransferStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCESS = "success", "Success"
    FAILED = "failed", "Failed"


class BridgeTransfer(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bridge_transfers"
    )
    source_platform = models.CharField(max_length=50)
    target_platform = models.CharField(max_length=50)
    source_file_ref = models.CharField(max_length=255)
    target_chat_ref = models.CharField(max_length=191)
    caption = models.CharField(max_length=1024, blank=True)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True)
    trigger_source = models.CharField(max_length=30, default="api")
    status = models.CharField(
        max_length=20, choices=TransferStatus.choices, default=TransferStatus.PENDING
    )
    upstream_response = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "bridge_transfers"
        ordering = ("-created_at",)
        unique_together = (("user", "idempotency_key"),)
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["source_platform", "target_platform"]),
            models.Index(fields=["user", "idempotency_key"]),
        ]

    def mark_success(self, response_payload: dict) -> None:
        self.status = TransferStatus.SUCCESS
        self.upstream_response = response_payload
        self.error_message = ""
        self.completed_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "upstream_response",
                "error_message",
                "completed_at",
                "updated_at",
            ]
        )

    def mark_failed(self, message: str) -> None:
        self.status = TransferStatus.FAILED
        self.error_message = message
        self.completed_at = timezone.now()
        self.save(update_fields=["status", "error_message", "completed_at", "updated_at"])


class UIState(models.Model):
    """The single-active-panel FSM context of one chat (``last_active_inline_msg_id``).

    A persistent reply key (or a ``❌ بستن`` close press) has to delete the
    inline panel that is currently alive in the chat before the new interface
    is sent — and gunicorn runs several workers, so that id cannot live in a
    per-process dict. One row per ``(platform, chat_id)`` keeps the id where
    every worker can see it: in the private chats where the panel lives the
    chat id **is** the user id, so this is the user's FSM context; in a group
    the row stays scoped to the group the panel was opened in.

    Attributes:
        platform: Platform name (``telegram`` / ``bale``).
        chat_id: Chat holding the panel.
        user_id: Who opened it (informational; may be empty).
        last_active_inline_msg_id: Message id of the alive panel, or empty.
        updated_at: Last write, for diagnostics.
    """

    platform = models.CharField(max_length=32)
    chat_id = models.CharField(max_length=64)
    user_id = models.CharField(max_length=64, blank=True, default="")
    last_active_inline_msg_id = models.CharField(max_length=32, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bridge_ui_state"
        constraints = [
            models.UniqueConstraint(
                fields=["platform", "chat_id"], name="uq_bridge_ui_state_platform_chat"
            ),
        ]

    def __str__(self) -> str:
        """Render ``platform:chat → message`` for logs and the shell."""
        return f"{self.platform}:{self.chat_id} → {self.last_active_inline_msg_id or '—'}"

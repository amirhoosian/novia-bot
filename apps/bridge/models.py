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

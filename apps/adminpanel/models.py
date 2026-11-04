"""Admin users and pending approval requests.

The configured owner has full authority. Ordinary admins receive operational
permission defaults unless ``permission_overrides`` records an owner decision.
Critical actions may also require owner approval through :class:`PendingApproval`.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class AdminRole(models.TextChoices):
    """Role of an admin record."""

    MAIN = "main", "مدیر اصلی"
    SUB = "sub", "مدیر فرعی"


class ApprovalStatus(models.TextChoices):
    """Lifecycle of a critical-action approval request."""

    PENDING = "pending", "در انتظار تایید"
    APPROVED = "approved", "تایید شده"
    REJECTED = "rejected", "رد شده"


class CriticalAction(models.TextChoices):
    """Actions that always need the main admin's approval."""

    WALLET_EDIT = "wallet_edit", "ویرایش کیف پول"
    DELETE_USER = "delete_user", "حذف کاربر"
    TOGGLE_SUBSCRIPTION = "toggle_subscription", "تغییر وضعیت اشتراک"
    PLAN_CREATE = "plan_create", "ساخت پلن"
    PLAN_EDIT = "plan_edit", "ویرایش پلن"
    PLAN_DELETE = "plan_delete", "حذف پلن"
    ADMIN_ADD = "admin_add", "افزودن مدیر"
    ADMIN_REMOVE = "admin_remove", "حذف مدیر"
    ADMIN_PERMS = "admin_perms", "تغییر دسترسی مدیر"


class AdminUser(models.Model):
    """A bot administrator identified by platform + numeric user id."""

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="bale", db_index=True)
    role = models.CharField(max_length=10, choices=AdminRole.choices, default=AdminRole.SUB)
    permissions = models.JSONField(default=list, blank=True)
    permission_overrides = models.JSONField(null=True, blank=True, default=None)
    added_by = models.CharField(max_length=191, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_users"
        unique_together = (("user_id", "platform"),)
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} ({self.role})"

    @property
    def is_main(self) -> bool:
        """Whether this record is the main admin."""
        return self.role == AdminRole.MAIN

    def has_permission(self, permission: str) -> bool:
        """Return whether the admin holds ``permission``.

        Args:
            permission: Permission key, e.g. ``wallet``.

        Returns:
            ``True`` for the configured owner or when granted by the
            effective permission defaults and owner overrides.
        """
        from .permissions import has_admin_permission

        return has_admin_permission(self, permission)


class PendingApproval(models.Model):
    """A critical action waiting for the main admin's decision."""

    action = models.CharField(max_length=40, choices=CriticalAction.choices)
    payload = models.JSONField(default=dict, blank=True)
    description = models.CharField(max_length=255, blank=True)
    requested_by = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="bale")
    status = models.CharField(
        max_length=20, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING
    )
    decided_by = models.CharField(max_length=191, blank=True)
    result = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "pending_approvals"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.action} by {self.requested_by} [{self.status}]"

    def approve(self, *, decided_by: str = "", result: str = "") -> None:
        """Mark the request as approved."""
        self.status = ApprovalStatus.APPROVED
        self.decided_by = decided_by
        self.result = result[:2000]
        self.decided_at = timezone.now()
        self.save(update_fields=["status", "decided_by", "result", "decided_at"])

    def reject(self, *, decided_by: str = "", reason: str = "") -> None:
        """Mark the request as rejected."""
        self.status = ApprovalStatus.REJECTED
        self.decided_by = decided_by
        self.result = reason[:2000]
        self.decided_at = timezone.now()
        self.save(update_fields=["status", "decided_by", "result", "decided_at"])


class AdminAuditLog(models.Model):
    """One punitive action an admin took, with its mandatory reason.

    Written by :mod:`apps.adminpanel.restrictions` for every ban, restriction
    and fine, so "who did what to whom, and why" survives the chat history.

    Attributes:
        admin_id: Admin who acted.
        platform: Platform the action happened on.
        action: Restriction kind (``ban`` / ``restrict`` / ``fine`` / ``unban``).
        target_id: Affected user id.
        reason: The mandatory reason given at the time.
        detail: Extra context (amount, previous state …).
        created_at: When it happened.
    """

    admin_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    action = models.CharField(max_length=20, db_index=True)
    target_id = models.CharField(max_length=191, db_index=True)
    reason = models.CharField(max_length=255)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "admin_audit_log"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["target_id", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.action}:{self.target_id} by {self.admin_id}"

    def save(self, *args, **kwargs):  # noqa: D102 - immutability guard
        """Refuse updates: audit rows are append-only evidence.

        Raises:
            ValidationError: When this row already exists (an update attempt).
        """
        from django.core.exceptions import ValidationError

        if self.pk is not None:
            raise ValidationError("Audit rows are immutable; append a new row instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):  # noqa: D102 - immutability guard
        """Refuse deletion: audit rows outlive the actions they describe.

        Raises:
            ValidationError: Always — audit rows are permanent.
        """
        from django.core.exceptions import ValidationError

        raise ValidationError("Audit rows are permanent and cannot be deleted.")

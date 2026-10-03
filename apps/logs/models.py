"""The ``EventLog`` table: one row per operational event.

Events are the durable half of the logging feature — the channel message is
best-effort, the row is not. Everything the mission asks to *track* lands
here: user lifecycle (joins, referral deep links, plan activation/expiry),
file & tool usage (including quota refusals and abuse flags) and the
financial audit trail (top-up attempts, receipts, wallet credits, coupon
redemptions).

Rows are append-only in practice: only :class:`EventLog.dispatched` is ever
flipped, and only to remember whether the channel copy went out.
"""

from __future__ import annotations

from django.db import models


class EventLog(models.Model):
    """One operational event with its rendered message and machine context.

    Attributes:
        event: Event id (see the ``EVENT_*``-style class constants).
        severity: ``info``, ``warning`` or ``alert`` (abuse/rate-limit).
        platform: Platform the event happened on.
        user_id: Subject platform user id (``""`` when not user-scoped).
        username: ``@username`` snapshot at record time (may be empty).
        summary: Human-readable Persian line (``{who}`` already resolved).
        detail: Extra machine context (amounts, scopes, error text …).
        ref_kind: Optional subject kind (``topup``, ``coupon``, …).
        ref_id: Optional subject id inside :attr:`ref_kind`.
        dispatched: Whether the channel copy was delivered.
        created_at: When it happened.
    """

    # Event ids — plain strings keep mypy clean without django-stubs.
    USER_JOINED = "user_joined"
    REFERRAL = "referral"
    PLAN_ACTIVATED = "plan_activated"
    PLAN_EXPIRED = "plan_expired"
    TOOL_USAGE = "tool_usage"
    QUOTA_EXCEEDED = "quota_exceeded"
    TOPUP_ATTEMPT = "topup_attempt"
    TOPUP_RECEIPT = "topup_receipt"
    WALLET_CREDIT = "wallet_credit"
    COUPON_REDEEMED = "coupon_redeemed"
    CHANNEL_ERROR = "channel_error"

    #: Severity ladder (escalation happens in ``EventLogService``).
    SEVERITY_INFO = "info"
    SEVERITY_WARNING = "warning"
    SEVERITY_ALERT = "alert"

    event = models.CharField(max_length=40, db_index=True)
    severity = models.CharField(max_length=16, default=SEVERITY_INFO, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, blank=True, default="", db_index=True)
    username = models.CharField(max_length=150, blank=True, default="")
    summary = models.TextField()
    detail = models.JSONField(default=dict, blank=True)
    ref_kind = models.CharField(max_length=32, blank=True, default="", db_index=True)
    ref_id = models.CharField(max_length=191, blank=True, default="", db_index=True)
    dispatched = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "event_log"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["event", "-created_at"]),
            models.Index(fields=["user_id", "event"]),
        ]

    def __str__(self) -> str:
        return f"{self.event}:{self.user_id or '-'} @ {self.created_at:%Y-%m-%d %H:%M:%S}"

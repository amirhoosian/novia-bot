"""Billing models: promotion coupons, their redemptions and usage counters."""

from __future__ import annotations

from django.db import models


class CouponKind(models.TextChoices):
    """How a coupon reduces the price."""

    PERCENT = "percent", "درصدی"
    FIXED = "fixed", "مبلغ ثابت"


class Coupon(models.Model):
    """A promotion code the SuperAdmin hands out.

    Attributes:
        code: Unique machine code (stored lowercase).
        title: Persian label shown in the panel.
        kind: ``percent`` (value = 1–100) or ``fixed`` (value = rials).
        value: The discount size in the unit ``kind`` defines.
        min_amount: Plans cheaper than this do not qualify (rials).
        first_time_only: Only buyers with no prior payment may redeem.
        max_uses: Total redemption cap (``None`` = unlimited).
        used_count: Redemptions recorded so far.
        is_active: ``False`` = archived/cancelled, never applied.
        expires_at: Dead after this instant (inclusive end = now < expiry).
        created_by: Admin id that created it.
    """

    code = models.SlugField(max_length=50, unique=True)
    title = models.CharField(max_length=64, blank=True, default="")
    kind = models.CharField(max_length=10, choices=CouponKind.choices, default=CouponKind.PERCENT)
    value = models.BigIntegerField(default=0)
    min_amount = models.BigIntegerField(default=0)
    first_time_only = models.BooleanField(default=False)
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    used_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=191, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "billing_coupons"
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.code} ({self.get_kind_display()} {self.value})"

    @property
    def is_expired(self) -> bool:
        """Whether the coupon is past its expiry instant."""
        from django.utils import timezone

        return self.expires_at is not None and timezone.now() >= self.expires_at

    @property
    def uses_left(self) -> int | None:
        """Redemptions still allowed (``None`` = unlimited)."""
        if self.max_uses is None:
            return None
        return max(0, int(self.max_uses) - int(self.used_count))

    def final_price(self, base_price: int) -> int:
        """Return the price after this coupon (never below zero).

        Args:
            base_price: Original price in rials.

        Returns:
            Discounted price in rials.
        """
        base = int(base_price)
        if self.kind == CouponKind.PERCENT:
            discount = (base * int(self.value)) // 100
        else:
            discount = int(self.value)
        return max(0, base - discount)


class CouponRedemption(models.Model):
    """One user's successful use of one coupon.

    The unique pair ``(coupon, platform, user_id)`` is what stops the same
    customer from redeeming one code twice, and it doubles as the audit trail
    behind ``Coupon.used_count``.

    Attributes:
        coupon: The redeemed coupon.
        platform: Platform the buyer came from.
        user_id: Buyer's platform id.
        amount: Rials discounted at redemption time.
        created_at: When it happened.
    """

    coupon = models.ForeignKey(Coupon, on_delete=models.CASCADE, related_name="redemptions")
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    amount = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "billing_coupon_redemptions"
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["coupon", "platform", "user_id"],
                name="unique_coupon_redeem_per_user",
            )
        ]

    def __str__(self) -> str:
        return f"coupon {self.coupon_id} → {self.platform}:{self.user_id}"


class UsageScope(models.TextChoices):
    """What kind of daily quota a usage row consumes."""

    TOOL = "tool", "ابزار فایل"
    DOWNLOAD = "download", "دانلود"


class ToolUsage(models.Model):
    """One recorded operation against a daily plan quota.

    Written by :class:`apps.billing.services.QuotaService` on every tool run
    and every remote download (the bot pipeline, the Mini App converter and
    ``/download``), whether or not the plan actually caps the scope — so the
    analytics dashboard sees complete consumption numbers.

    Attributes:
        platform: Platform the operation happened on.
        user_id: Who ran it.
        scope: ``tool`` or ``download``.
        action: Concrete action id (``pdf_lock``, ``url``, …).
        created_at: When it happened (indexed for "today" counting).
    """

    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    scope = models.CharField(max_length=20, choices=UsageScope.choices, default=UsageScope.TOOL)
    action = models.CharField(max_length=50, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "billing_tool_usage"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["platform", "user_id", "scope", "created_at"])]

    def __str__(self) -> str:
        return f"{self.scope}:{self.action} by {self.user_id}"

"""Subscription models: plans, user subscriptions, discounts and exemptions."""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class Plan(models.Model):
    """A purchasable subscription plan.

    ``duration_days`` is validated to 1–365 so custom admin plans stay sane.
    """

    code = models.SlugField(max_length=50, unique=True)
    title = models.CharField(max_length=64)
    description = models.CharField(max_length=255, blank=True)
    price = models.BigIntegerField(default=0, help_text="قیمت به ریال")
    currency = models.CharField(max_length=10, default="IRR")
    duration_days = models.PositiveIntegerField(default=30)
    is_active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=0)
    #: Owning catalog item. Products are the top-level toggles: a product may
    #: be disabled while one of its plans stays purchasable.
    product = models.ForeignKey(
        "payments.Product",
        on_delete=models.PROTECT,
        related_name="plans",
        null=True,
        blank=True,
        db_index=True,
    )
    #: Daily quotas enforced per subscriber (keys: ``file_max_mb``,
    #: ``tool_uses_per_day``, ``downloads_per_day``; absent/0 = unlimited).
    quotas = models.JSONField(default=dict, blank=True)
    #: Per-plan feature flags (``{feature: bool}``; absent = allowed).
    features = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "plans"
        ordering = ("sort_order", "price", "id")

    def __str__(self) -> str:
        return f"{self.title} ({self.price:,} IRR / {self.duration_days} روز)"

    @property
    def is_free(self) -> bool:
        """Whether the plan costs nothing."""
        return int(self.price) == 0

    def clean(self) -> None:
        """Validate the duration window (1–365 days).

        Raises:
            ValidationError: When the duration is out of range.
        """
        from django.core.exceptions import ValidationError

        if not 1 <= int(self.duration_days) <= 365:
            raise ValidationError({"duration_days": "مدت اشتراک باید بین ۱ تا ۳۶۵ روز باشد."})


class Subscription(models.Model):
    """A user active subscription to a plan."""

    platform = models.CharField(max_length=50, default="bale", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    plan = models.ForeignKey(
        Plan, on_delete=models.PROTECT, related_name="subscriptions", null=True, blank=True
    )
    started_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    is_active = models.BooleanField(default=True)
    source = models.CharField(max_length=20, default="manual")
    payment = models.ForeignKey(
        "payments.Payment",
        on_delete=models.SET_NULL,
        related_name="subscriptions",
        null=True,
        blank=True,
    )
    #: Whether the expiry has already been logged as an event (a one-time
    #: transition flag, reset by the next :meth:`SubscriptionService.activate`).
    expiry_logged = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_subscriptions"
        unique_together = (("platform", "user_id"),)
        indexes = [models.Index(fields=["platform", "user_id", "is_active"])]

    def __str__(self) -> str:
        plan = self.plan.title if self.plan else "—"
        return f"{self.platform}:{self.user_id} [{plan}] active={self.is_active}"

    @property
    def is_expired(self) -> bool:
        """Whether the subscription has passed its expiry date."""
        if self.expires_at is None:
            return False
        return timezone.now() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        """Whether the subscription is usable right now."""
        return bool(self.is_active and not self.is_expired)

    @property
    def remaining_days(self) -> int:
        """Whole days left before expiry (0 when inactive/expired)."""
        if not self.is_valid or self.expires_at is None:
            return 0
        return max(0, (self.expires_at - timezone.now()).days)

    def deactivate(self) -> None:
        """Cancel the subscription."""
        self.is_active = False
        self.save(update_fields=["is_active", "updated_at"])


class Discount(models.Model):
    """A percentage or fixed-amount discount applied to plan prices."""

    code = models.SlugField(max_length=50, unique=True)
    title = models.CharField(max_length=64)
    percent = models.PositiveIntegerField(default=0, help_text="درصد تخفیف (۰ تا ۱۰۰)")
    amount = models.BigIntegerField(default=0, help_text="مبلغ ثابت تخفیف")
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    used_count = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "discounts"
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.title} ({self.percent}%)"

    @property
    def is_expired(self) -> bool:
        """Whether the discount code has passed its expiry date."""
        return self.expires_at is not None and timezone.now() >= self.expires_at

    @property
    def is_usable(self) -> bool:
        """Whether the code can still be redeemed."""
        if not self.is_active or self.is_expired:
            return False
        return self.max_uses is None or self.used_count < self.max_uses

    def apply(self, price: int) -> int:
        """Return the discounted price (never below zero).

        Args:
            price: Original price.

        Returns:
            The price after this discount.
        """
        value = int(price) - (int(price) * int(self.percent) // 100) - int(self.amount)
        return max(0, value)


class Exemption(models.Model):
    """A user who never needs to pay (staff, testers, winners)."""

    platform = models.CharField(max_length=50, default="bale")
    user_id = models.CharField(max_length=191, db_index=True)
    plan_code = models.CharField(max_length=50, blank=True, help_text="خالی = همه پلن‌ها")
    reason = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    granted_by = models.CharField(max_length=191, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "exemptions"
        unique_together = (("platform", "user_id", "plan_code"),)
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} → {self.plan_code or 'همه'}"

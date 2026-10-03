"""Django admin registrations for the billing engine."""

from __future__ import annotations

from django.contrib import admin

from .models import Coupon, CouponRedemption, ToolUsage


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    """Read-mostly list of promotion codes (creation prefers the Mini App)."""

    list_display = ("code", "kind", "value", "used_count", "max_uses", "is_active", "expires_at")
    list_filter = ("kind", "is_active")
    search_fields = ("code", "title")


@admin.register(CouponRedemption)
class CouponRedemptionAdmin(admin.ModelAdmin):
    """Audit view of who redeemed what (append-only via the model guard)."""

    list_display = ("coupon", "platform", "user_id", "amount", "created_at")
    search_fields = ("user_id", "coupon__code")


@admin.register(ToolUsage)
class ToolUsageAdmin(admin.ModelAdmin):
    """Daily usage counters behind the plan quotas."""

    list_display = ("scope", "action", "platform", "user_id", "created_at")
    list_filter = ("scope", "platform")

"""Django admin registration for the subscriptions app."""

from django.contrib import admin

from .models import Discount, Exemption, Plan, Subscription


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "price", "duration_days", "is_active")
    search_fields = ("code", "title")
    list_filter = ("is_active", "is_default")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user_id", "platform", "plan", "expires_at", "is_active")
    search_fields = ("user_id",)
    list_filter = ("platform", "is_active")


@admin.register(Discount)
class DiscountAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "percent", "amount", "used_count", "is_active")
    search_fields = ("code", "title")


@admin.register(Exemption)
class ExemptionAdmin(admin.ModelAdmin):
    list_display = ("user_id", "platform", "plan_code", "is_active")
    search_fields = ("user_id",)

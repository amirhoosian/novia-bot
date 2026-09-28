"""Django admin registration for the payments app."""

from django.contrib import admin

from .models import Payment, PaymentLog


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "user_id", "plan_code", "amount", "status", "created_at")
    search_fields = ("user_id", "payload", "transaction_id")
    list_filter = ("status", "plan_code", "is_sandbox")


@admin.register(PaymentLog)
class PaymentLogAdmin(admin.ModelAdmin):
    list_display = ("id", "payment", "event", "created_at")
    list_filter = ("event",)

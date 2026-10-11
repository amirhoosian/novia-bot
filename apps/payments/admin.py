"""Django admin registration for the payments app."""

from django.contrib import admin

from .models import Payment, PaymentLog, TopUp, CardInfo, PaymentRequest


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "user_id", "plan_code", "amount", "status", "created_at")
    search_fields = ("user_id", "payload", "transaction_id")
    list_filter = ("status", "plan_code", "is_sandbox")


@admin.register(PaymentLog)
class PaymentLogAdmin(admin.ModelAdmin):
    list_display = ("id", "payment", "event", "created_at")
    list_filter = ("event",)


@admin.register(TopUp)
class TopUpAdmin(admin.ModelAdmin):
    """Admin interface for manual card-to-card top-ups.

    Displays the workflow status, amount, currency snapshot, card snapshot,
    receipt metadata, and review details. Approval/rejection is auditable.
    """

    list_display = (
        "id", "user_id", "platform", "amount", "currency", "method",
        "status", "reviewed_by", "created_at"
    )
    list_filter = ("status", "method", "platform", "currency")
    search_fields = ("user_id", "username")
    readonly_fields = ("user_id", "platform", "username", "amount", "currency", "method",
                       "status", "receipt_image", "authority", "start_url",
                       "gateway_ref", "admin_note", "reviewed_by", "reviewed_at",
                       "paid_at", "created_at", "updated_at")

    def has_add_permission(self, request) -> bool:
        """Top-ups are created through the bot workflow, not the admin UI."""
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        """Terminal requests (paid/rejected) cannot be edited."""
        if obj and obj.status in ("paid", "rejected", "expired"):
            return False
        return True


@admin.register(CardInfo)
class CardAdmin(admin.ModelAdmin):
    list_display = ("id", "card_number", "card_holder", "bank_name", "is_active", "daily_limit", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("card_number", "card_holder", "bank_name")


@admin.register(PaymentRequest)
class PaymentRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "user_id", "platform", "amount", "currency", "status", "created_at")
    list_filter = ("status", "platform")
    search_fields = ("user_id", "username")

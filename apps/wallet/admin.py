"""Django admin registration for the wallet app."""

from django.contrib import admin

from .models import Wallet, WalletTransaction


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ("user_id", "platform", "balance", "currency", "updated_at")
    search_fields = ("user_id",)
    list_filter = ("platform", "currency")


@admin.register(WalletTransaction)
class WalletTransactionAdmin(admin.ModelAdmin):
    list_display = ("id", "wallet", "amount", "type", "balance_after", "created_at")
    search_fields = ("wallet__user_id", "description")
    list_filter = ("type",)

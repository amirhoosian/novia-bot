from django.contrib import admin

from .models import BridgeTransfer


@admin.register(BridgeTransfer)
class BridgeTransferAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "source_platform",
        "target_platform",
        "status",
        "created_at",
        "completed_at",
    )
    list_filter = ("status", "source_platform", "target_platform", "created_at")
    search_fields = ("source_file_ref", "target_chat_ref", "user__email", "user__phone_number")

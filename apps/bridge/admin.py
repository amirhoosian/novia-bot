from django.contrib import admin

from config.feature_flags import FEATURE_FLAGS

from .models import BridgeTransfer

# [DISABLED:FILE_LOG] The transfer-log model stays in the schema (migrations depend on it)
# but is hidden from the admin while file transfer itself is disabled.
# Re-enable: FEATURE_FILE_LOG=true (requires FEATURE_FILE_TRANSFER=true for data to exist)
if FEATURE_FLAGS["FILE_LOG"]:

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
        search_fields = (
            "source_file_ref",
            "target_chat_ref",
            "user__email",
            "user__phone_number",
        )

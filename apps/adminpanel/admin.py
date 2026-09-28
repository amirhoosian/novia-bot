"""Django admin registration for the admin panel app."""

from django.contrib import admin

from .models import AdminUser, PendingApproval


@admin.register(AdminUser)
class AdminUserAdmin(admin.ModelAdmin):
    list_display = ("user_id", "platform", "role", "is_active", "added_by", "created_at")
    search_fields = ("user_id",)
    list_filter = ("role", "is_active", "platform")


@admin.register(PendingApproval)
class PendingApprovalAdmin(admin.ModelAdmin):
    list_display = ("id", "action", "requested_by", "status", "created_at", "decided_at")
    search_fields = ("requested_by", "description")
    list_filter = ("status", "action")

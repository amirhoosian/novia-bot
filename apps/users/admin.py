"""Django admin registration for user profiles."""

from django.contrib import admin

from .models import UserProfile


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user_id", "username", "first_name", "platform", "is_banned", "last_seen_at")
    search_fields = ("user_id", "username", "first_name", "last_name")
    list_filter = ("platform", "is_banned", "is_premium")

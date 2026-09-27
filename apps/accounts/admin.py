from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from config.feature_flags import FEATURE_FLAGS

from .models import User

# [DISABLED:CUSTOM_USER] The custom user model stays in the schema (AUTH_USER_MODEL and
# BridgeTransfer FK depend on it, and migrations already shipped), but the account
# management surface is switched off in v1. New v1 code identifies end users by
# `platform_user_id` instead of by an accounts.User row (see ChatMessage in Objective 6).
# Re-enable: FEATURE_CUSTOM_USER=true (and FEATURE_JWT_API=true for the API endpoints)
if FEATURE_FLAGS["CUSTOM_USER"]:

    @admin.register(User)
    class UserAdmin(DjangoUserAdmin):
        model = User
        ordering = ("-date_joined",)
        list_display = ("id", "email", "phone_number", "is_staff", "is_active", "date_joined")
        search_fields = ("email", "phone_number", "first_name", "last_name")

        fieldsets = (
            (None, {"fields": ("email", "phone_number", "password")}),
            ("Personal info", {"fields": ("first_name", "last_name")}),
            (
                "Permissions",
                {
                    "fields": (
                        "is_active",
                        "is_staff",
                        "is_superuser",
                        "groups",
                        "user_permissions",
                    )
                },
            ),
            ("Important dates", {"fields": ("last_login", "date_joined")}),
        )

        add_fieldsets = (
            (
                None,
                {
                    "classes": ("wide",),
                    "fields": (
                        "email",
                        "phone_number",
                        "password1",
                        "password2",
                        "is_staff",
                        "is_active",
                    ),
                },
            ),
        )

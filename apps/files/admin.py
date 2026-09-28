"""Django admin registration for the files app."""

from django.contrib import admin

from .models import UploadedFile


@admin.register(UploadedFile)
class UploadedFileAdmin(admin.ModelAdmin):
    list_display = ("id", "user_id", "filename", "action", "size", "created_at")
    search_fields = ("user_id", "filename")
    list_filter = ("action", "platform")

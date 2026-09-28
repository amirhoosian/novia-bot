"""Models for the offline (no-AI) file tools."""

from __future__ import annotations

from django.db import models


class FileAction(models.TextChoices):
    """Supported offline operations."""

    EXTRACT = "extract", "استخراج متن"
    WORDCOUNT = "wordcount", "شمارش کلمات"
    CONVERT = "convert", "تبدیل"
    OCR = "ocr", "تایپ نوری"
    MERGE = "merge", "ادغام"
    SPLIT = "split", "تقسیم"
    COMPRESS = "compress", "فشرده‌سازی"
    UPPER = "upper", "بزرگ کردن حروف"
    LOWER = "lower", "کوچک کردن حروف"
    TRIM = "trim", "حذف فاصله اضافه"
    COUNT = "count", "شمارش"
    DEDUPE = "dedupe", "حذف تکراری‌ها"


class UploadedFile(models.Model):
    """A file the user sent to the bot, plus the result of the last action."""

    platform = models.CharField(max_length=50, default="bale", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    file_ref = models.CharField(max_length=255)
    filename = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=100, blank=True)
    size = models.BigIntegerField(default=0)
    action = models.CharField(max_length=20, choices=FileAction.choices, blank=True, default="")
    result_summary = models.TextField(blank=True)
    result_file = models.FileField(upload_to="results/", blank=True, null=True)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "uploaded_files"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["user_id", "platform", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.filename} ({self.action or 'pending'})"

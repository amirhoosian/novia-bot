"""Models for the offline (no-AI) file tools."""

from __future__ import annotations

from django.db import models
from django.utils import timezone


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
    # --- images ---------------------------------------------------------
    IMG2PDF = "img2pdf", "عکس به PDF"
    PDF2IMG = "pdf2img", "PDF به عکس"
    RESIZE = "resize", "تغییر اندازه عکس"
    COMPRESS_IMG = "compress_img", "فشرده‌سازی عکس"
    # --- PDF ------------------------------------------------------------
    PDF_LOCK = "pdf_lock", "قفل PDF"
    PDF_UNLOCK = "pdf_unlock", "باز کردن قفل PDF"
    PDF_WATERMARK = "pdf_watermark", "واترمارک PDF"
    PDF_ROTATE = "pdf_rotate", "چرخاندن صفحات"
    PDF_DELETE_PAGES = "pdf_delete_pages", "حذف صفحات"
    PDF_EXTRACT_PAGES = "pdf_extract_pages", "استخراج صفحات"
    # --- protection / hiding -------------------------------------------
    ARCHIVE_LOCK = "archive_lock", "قفل فایل با رمز"
    ARCHIVE_UNLOCK = "archive_unlock", "باز کردن قفل فایل"
    IMG_WATERMARK = "img_watermark", "واترمارک عکس"
    STEG_HIDE = "steg_hide", "مخفی کردن متن در عکس"
    STEG_REVEAL = "steg_reveal", "استخراج متن مخفی"
    # --- text -----------------------------------------------------------
    SORT_LINES = "sort_lines", "مرتب‌سازی خطوط"
    FIX_PERSIAN = "fix_persian", "تصحیح حروف فارسی"
    ADD_NUMBERS = "add_numbers", "شماره‌گذاری خطوط"
    REVERSE_TEXT = "reverse_text", "وارونه‌سازی متن"
    # --- special (universal file suite) ----------------------------------
    CORRUPT = "corrupt", "خراب‌کردن فایل"
    REPAIR = "repair", "ترمیم فایل"
    # --- project & document utilities ------------------------------------
    PDF_IMAGES = "pdf_images", "استخراج تصاویر داخل PDF"
    ZIP = "zip", "فشرده‌سازی ZIP"
    UNZIP = "unzip", "استخراج ZIP"
    PROJECT = "project", "ساخت پوشه پروژه"
    BATCH_RENAME = "batch_rename", "تغییر نام دسته‌جمعی"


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


class ProcessedFile(models.Model):
    """Cache of processed file results (1-hour TTL).

    Attributes:
        user_id: Owner id.
        platform: Platform name.
        file_hash: SHA-256 hash of the original file bytes.
        command: The file action that was run (``extract``, ``compress``, ...).
        result_path: Path to the processed file on disk.
        result_filename: Original name of the cached output file.
        result_summary: Short Persian summary of the result.
        result_text: Cached text output (empty for binary results).
        created_at: When the result was cached.
    """

    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="bale")
    file_hash = models.CharField(max_length=64, db_index=True)
    command = models.CharField(max_length=20)
    result_path = models.CharField(max_length=500, blank=True)
    result_filename = models.CharField(max_length=255, blank=True)
    result_summary = models.TextField(blank=True)
    result_text = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "processed_files"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["user_id", "file_hash", "command"])]

    def __str__(self) -> str:
        return f"{self.command}:{self.file_hash[:12]}"


class TempFile(models.Model):
    """A download parked on disk while a tool runs on it.

    The bytes are copied out of memory so the run can be cleaned up
    deterministically: the copy is deleted **immediately** once the result has
    been uploaded (or the run failed), and :data:`TEMP_TTL_HOURS` is only the
    safety net for a crash in between. The row is created when the upload
    lands and closed (``processed`` / ``error`` / ``deleted_at``) when the
    bytes leave the disk.

    Attributes:
        path: Path of the parked copy under ``media/uploads/``.
        user_id: Owner id.
        platform: Platform the download came from.
        file_ref: Platform file reference, so the parked copy can be found
            again without downloading the same bytes a second time.
        result_path: Path of a result file a tool wrote (empty for the common
            in-memory case) — the cleanup removes it too.
        created_at: When the bytes landed.
        processed: Whether a result was produced from them.
        error: Failure text when the run failed (empty otherwise).
        deleted_at: When the bytes left the disk (immediately after the upload,
            normally); ``NULL`` while they are still parked.
    """

    path = models.CharField(max_length=500)
    user_id = models.CharField(max_length=191, db_index=True)
    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    file_ref = models.CharField(max_length=255, blank=True, default="", db_index=True)
    result_path = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    processed = models.BooleanField(default=False)
    error = models.CharField(max_length=255, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "temp_files"
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["platform", "user_id", "file_ref"])]

    def __str__(self) -> str:
        name = self.path.rsplit("/", 1)[-1]
        if self.deleted_at is not None:
            state = "removed"
        elif self.error:
            state = "error"
        elif self.processed:
            state = "done"
        else:
            state = "pending"
        return f"{name} ({state})"


#: Hours a parked upload may stay on disk before ``cleanup_temp_files``
#: deletes it — success or failure, the file always leaves the disk.
TEMP_TTL_HOURS = 3


class PendingState(models.Model):
    """What one user on one platform is currently waiting for.

    This row **is** the File Tools workflow state. ``PendingActionStore`` is a
    thin view over it, so the answer to "which tool did this user pick, and is
    it waiting for a file, a format or a password?" lives in the database that
    every gunicorn worker already shares.

    Why the database and not a cache
    --------------------------------
    Production runs ``gunicorn --workers 3`` (``scripts/deploy.sh``) with
    ``gthread`` threads (``gunicorn.conf.py``) and no shared cache backend —
    ``ASYNC_TASKS`` (Celery/Redis) is a disabled feature, so Django's default
    ``LocMemCache`` is process-local. A store built on it therefore gave each
    worker its own private copy of the user's state: the worker that received
    the file knew about it, the worker that received the password did not, and
    the password fell through to the generic tool picker. This row removes that
    failure mode by construction.

    Attributes:
        platform: Platform the user is chatting on.
        user_id: User id.
        action: Intent id — a :class:`FileAction` value, or a bridge intent
            such as ``ask``/``summarize``. Free-form on purpose: the store is
            shared with the AI handlers, so ``FileAction.choices`` would lie.
        argument: The detail the tool is waiting for (password, size, pages).
        stage: Conversation stage, see ``PendingActionStore.STAGE_*``.
        file_id: Platform reference of an upload that arrived before a tool.
        file_name: Its name, as reported by the platform.
        mime_type: Its mime type.
        size: Its size in bytes, when known.
        chat_id: Chat the answer must go to.
        message_id: Message carrying the upload (for edit-in-place).
        handle: Callback reference of the stored upload (``UploadedFile`` id).
        notified: Whether the "waiting for a file" hint was already sent.
        merge_parts: Parked ``/merge`` parts — see ``apps.files.state``.
        expires_at: Sliding deadline; a row past it is reaped on next read.
        version: Compare-and-swap token for read-modify-write paths.
    """

    platform = models.CharField(max_length=50, db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)

    action = models.CharField(max_length=50, blank=True, default="")
    argument = models.TextField(blank=True, default="")
    stage = models.CharField(max_length=32, blank=True, default="")

    file_id = models.CharField(max_length=255, blank=True, default="")
    file_name = models.CharField(max_length=255, blank=True, default="")
    mime_type = models.CharField(max_length=100, blank=True, default="")
    size = models.BigIntegerField(default=0)
    chat_id = models.CharField(max_length=191, blank=True, default="")
    message_id = models.CharField(max_length=191, blank=True, default="")
    handle = models.CharField(max_length=64, blank=True, default="")

    notified = models.BooleanField(default=False)
    merge_parts = models.JSONField(default=list, blank=True)

    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "pending_states"
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(fields=("platform", "user_id"), name="uniq_pending_state_owner")
        ]
        indexes = [models.Index(fields=("platform", "user_id", "expires_at"))]

    def __str__(self) -> str:
        return f"PendingState({self.platform}:{self.user_id} {self.action}/{self.stage})"

    @property
    def is_expired(self) -> bool:
        """Whether the sliding deadline has already passed."""
        return self.expires_at <= timezone.now()

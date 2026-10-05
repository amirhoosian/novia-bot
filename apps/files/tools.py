"""Dispatcher that maps a command + payload to a :class:`FileResult`.

The dispatcher is the single entry point used by the command layer, so the
chat handlers never touch libraries directly.
"""

from __future__ import annotations

import logging

from .models import FileAction, UploadedFile
from .services import (
    CONVERT_TARGETS,
    MAX_FILE_SIZE,
    OCR_LANGUAGES,
    FileResult,
    FileToolError,
    archive_lock,
    archive_unlock,
    check_size,
    compress_image,
    compress_pdf,
    compress_text,
    convert_file,
    count_chars,
    dedupe_lines,
    extract_text,
    fix_persian_text,
    human_size,
    image_to_pdf,
    image_watermark,
    merge_pdfs,
    number_lines_text,
    ocr_image,
    pdf_edit_pages,
    pdf_rotate,
    pdf_set_password,
    pdf_to_png,
    pdf_watermark,
    resize_image,
    resolve_ocr_language,
    reverse_lines_text,
    sort_lines_text,
    split_pdf,
    steg_hide,
    steg_reveal,
    to_lower,
    to_upper,
    trim_spaces,
    word_count,
)
from .special import corrupt_file, repair_file

logger = logging.getLogger(__name__)

#: Actions that operate on text the user types (no file needed).
TEXT_ACTIONS = {
    FileAction.UPPER: to_upper,
    FileAction.LOWER: to_lower,
    FileAction.TRIM: trim_spaces,
    FileAction.SORT_LINES: sort_lines_text,
    FileAction.FIX_PERSIAN: fix_persian_text,
    FileAction.ADD_NUMBERS: number_lines_text,
    FileAction.REVERSE_TEXT: reverse_lines_text,
}

#: Help text shown by ``/help`` and the ``/files`` menu.
ACTION_HELP: dict[str, str] = {
    str(FileAction.EXTRACT): "استخراج متن از PDF یا Word",
    str(FileAction.WORDCOUNT): "شمارش کلمات و کاراکترها",
    str(FileAction.CONVERT): "تبدیل فایل — بعد از فرستادن فایل، فرمت مقصد را انتخاب کنید",
    str(FileAction.OCR): "تایپ نوری تصویر — /ocr fa یا /ocr en (نیازمند Tesseract)",
    str(FileAction.MERGE): "ادغام چند فایل PDF",
    str(FileAction.SPLIT): "تقسیم PDF به چند بخش",
    str(FileAction.COMPRESS): "فشرده‌سازی فایل PDF",
    str(FileAction.UPPER): "بزرگ کردن حروف متن",
    str(FileAction.LOWER): "کوچک کردن حروف متن",
    str(FileAction.TRIM): "حذف فاصله‌های اضافه",
    str(FileAction.COUNT): "شمارش یک عبارت در متن",
    str(FileAction.DEDUPE): "حذف خطوط تکراری",
    str(FileAction.IMG2PDF): "تبدیل عکس به فایل PDF",
    str(FileAction.PDF2IMG): "تبدیل صفحات PDF به عکس PNG (در یک فایل ZIP)",
    str(FileAction.RESIZE): "تغییر اندازه عکس — /resize 800x600 یا /resize 800",
    str(FileAction.COMPRESS_IMG): "کاهش حجم عکس — /compress_img 70",
    str(FileAction.PDF_LOCK): "گذاشتن رمز روی PDF — /pdf_lock رمز",
    str(FileAction.PDF_UNLOCK): "برداشتن رمز از PDF — /pdf_unlock رمز",
    str(FileAction.PDF_WATERMARK): "واترمارک متنی روی همه صفحات — /pdf_watermark متن",
    str(FileAction.PDF_ROTATE): "چرخاندن صفحات PDF — /pdf_rotate 90",
    str(FileAction.PDF_DELETE_PAGES): "حذف صفحات — /pdf_delete_pages 1-3,5",
    str(FileAction.PDF_EXTRACT_PAGES): "نگه داشتن فقط چند صفحه — /pdf_extract_pages 1-3",
    str(FileAction.ARCHIVE_LOCK): "قفل هر فایل (Word، Excel، عکس، ZIP) با رمز — /archive_lock رمز",
    str(FileAction.ARCHIVE_UNLOCK): "باز کردن قفل آرشیو — /archive_unlock رمز",
    str(FileAction.IMG_WATERMARK): "واترمارک متنی روی عکس — /img_watermark متن",
    str(FileAction.STEG_HIDE): "مخفی کردن متن داخل عکس — /steg_hide متن",
    str(FileAction.STEG_REVEAL): "استخراج متن مخفی شده از عکس",
    str(FileAction.SORT_LINES): "مرتب‌سازی خطوط متن (عددی یا الفبایی)",
    str(FileAction.FIX_PERSIAN): "تصحیح حروف عربی ي و ك به ی و ک",
    str(FileAction.ADD_NUMBERS): "شماره‌گذاری ابتدای هر خط",
    str(FileAction.REVERSE_TEXT): "وارونه کردن ترتیب خطوط",
    str(FileAction.CORRUPT): "خراب‌کردن عمدی فایل (هدر فایل عوض می‌شود) — /corrupt",
    str(FileAction.REPAIR): "ترمیم فایل خراب‌شده PDF یا ZIP — /repair",
    str(FileAction.PDF_IMAGES): "استخراج تصاویر داخل PDF (خروجی ZIP) — /pdf_images",
    str(FileAction.ZIP): "فشرده‌سازی فایل در قالب ZIP — /zip",
    str(FileAction.UNZIP): "استخراج محتویات یک آرشیو ZIP — /unzip",
    str(FileAction.PROJECT): "ساخت پوشه پروژه با README و .gitignore — /project «نام»",
    str(FileAction.BATCH_RENAME): "تغییر نام دسته‌جمعی با الگو — /batch_rename «{n}_{stem}»",
}


def run_text_action(action: str, text: str, argument: str = "") -> FileResult:
    """Run a text-only action (no file involved).

    Args:
        action: One of :data:`TEXT_ACTIONS`, ``wordcount``, ``count`` or ``dedupe``.
        text: The text to process.
        argument: Optional extra argument (e.g. the needle for ``count``).

    Returns:
        A :class:`FileResult` with the transformed text and a summary.

    Raises:
        FileToolError: For an unknown action or empty input.
    """
    if not text.strip():
        raise FileToolError("متنی برای پردازش پیدا نشد.")
    if action in TEXT_ACTIONS:
        func = TEXT_ACTIONS[action]
        result = func(text)
        return FileResult(
            text=result,
            summary=f"✅ عملیات «{ACTION_HELP.get(action, action)}» انجام شد.",
            stats={"characters": len(result)},
        )
    if action == FileAction.WORDCOUNT:
        stats = word_count(text)
        return FileResult(
            text=(
                f"کلمات: {stats['words']}\n"
                f"کاراکترها: {stats['characters']}\n"
                f"حروف بدون فاصله: {stats['characters_no_spaces']}\n"
                f"خطوط: {stats['lines']}\n"
                f"جملات: {stats['sentences']}"
            ),
            summary=(
                f"🔢 کلمات: {stats['words']} | کاراکترها: {stats['characters']} | "
                f"خطوط: {stats['lines']} | جملات: {stats['sentences']}"
            ),
            stats=stats,
        )
    if action == FileAction.COUNT:
        needle = argument or " "
        stats = count_chars(text, needle)
        return FileResult(
            text=(
                f"عبارت «{needle}» {stats['occurrences']} بار تکرار شده است.\n"
                f"طول متن: {stats['characters']} کاراکتر"
            ),
            summary=f"🔢 «{needle}»: {stats['occurrences']} بار",
            stats=stats,
        )
    if action == FileAction.DEDUPE:
        clean, removed = dedupe_lines(text)
        return FileResult(
            text=clean,
            summary=f"🧹 {removed} خط تکراری حذف شد.",
            stats={"removed": removed},
        )
    raise FileToolError("این عملیات متنی پشتیبانی نمی‌شود.")


def run_file_action(action: str, data: bytes, filename: str = "", argument: str = "") -> FileResult:
    """Run a file-based action on raw bytes.

    Args:
        action: One of the file actions in :data:`ACTION_HELP`.
        data: The file bytes.
        filename: Original file name.
        argument: Optional argument (``/split 2``, ``/convert pdf``).

    Returns:
        A :class:`FileResult`.

    Raises:
        FileToolError: When the action fails or a dependency is missing.
    """
    if action == FileAction.OCR:
        return ocr_image(data, language=resolve_ocr_language(argument), filename=filename)
    if action == FileAction.COMPRESS:
        return compress_pdf(data, filename=filename)
    if action == FileAction.SPLIT:
        every = int(argument) if argument.strip().isdigit() else 1
        return split_pdf(data, every=every, filename=filename)
    if action == FileAction.MERGE:
        raise FileToolError("برای ادغام باید چند فایل را یکی‌یکی بفرستید.")
    if action == FileAction.CONVERT:
        return convert_file(data, filename, argument or "txt")
    if action == FileAction.IMG2PDF:
        return image_to_pdf(data, filename)
    if action == FileAction.PDF2IMG:
        return pdf_to_png(data, filename)
    if action == FileAction.RESIZE:
        return resize_image(data, argument)
    if action == FileAction.COMPRESS_IMG:
        return compress_image(data, argument or "70", filename)
    if action == FileAction.PDF_LOCK:
        return pdf_set_password(data, argument, remove=False)
    if action == FileAction.PDF_UNLOCK:
        return pdf_set_password(data, argument, remove=True)
    if action == FileAction.PDF_WATERMARK:
        return pdf_watermark(data, argument)
    if action == FileAction.PDF_ROTATE:
        return pdf_rotate(data, argument or "90")
    if action == FileAction.PDF_DELETE_PAGES:
        return pdf_edit_pages(data, argument, keep=False)
    if action == FileAction.PDF_EXTRACT_PAGES:
        return pdf_edit_pages(data, argument, keep=True)
    if action == FileAction.ARCHIVE_LOCK:
        return archive_lock(data, filename, argument)
    if action == FileAction.ARCHIVE_UNLOCK:
        return archive_unlock(data, filename, argument)
    if action == FileAction.IMG_WATERMARK:
        return image_watermark(data, argument, filename)
    if action == FileAction.CORRUPT:
        return corrupt_file(data, filename)
    if action == FileAction.REPAIR:
        return repair_file(data, filename)
    if action == FileAction.STEG_HIDE:
        return steg_hide(data, argument, filename)
    if action == FileAction.STEG_REVEAL:
        return steg_reveal(data, filename)
    if action == FileAction.EXTRACT:
        # Persian-safe extraction: the full text always goes out as a .txt
        # document (Telegram truncates long messages and mangles RTL), with a
        # short preview kept in the chat.
        from .projects import txt_result

        text = extract_text(data, filename)
        return txt_result(text, filename)
    if action == FileAction.PDF_IMAGES:
        from .projects import extract_pdf_images

        return extract_pdf_images(data, filename)
    if action == FileAction.UNZIP:
        from .projects import unzip_archive

        return unzip_archive(data, filename)
    if action == FileAction.PROJECT:
        from .projects import make_project_zip

        return make_project_zip(argument or "پروژه")
    if action == FileAction.ZIP:
        from .projects import zip_files

        return zip_files([(filename or "file", data)], filename or "archive.zip")
    if action == FileAction.BATCH_RENAME:
        # Single-file runs are still useful: rename one file with the template.
        from .projects import batch_rename

        return batch_rename([(filename or "file", data)], argument or "{stem}_{n}")
    if action in (
        FileAction.WORDCOUNT,
        FileAction.COUNT,
        FileAction.DEDUPE,
        FileAction.UPPER,
        FileAction.LOWER,
        FileAction.TRIM,
        FileAction.SORT_LINES,
        FileAction.FIX_PERSIAN,
        FileAction.ADD_NUMBERS,
        FileAction.REVERSE_TEXT,
    ):
        # Text tools work on files too: read the text out, then transform it.
        return run_text_action(action, extract_text(data, filename), argument)
    raise FileToolError("این عملیات فایل پشتیبانی نمی‌شود.")


def merge_uploaded(files: list[tuple[str, bytes]]) -> FileResult:
    """Merge several uploaded PDFs.

    Args:
        files: ``(filename, bytes)`` pairs.

    Returns:
        A :class:`FileResult` with the merged PDF.
    """
    return merge_pdfs(files)


def save_result(
    *,
    user_id: str,
    platform: str,
    file_ref: str,
    filename: str,
    mime_type: str,
    size: int,
    action: str,
    result: FileResult | None,
    error: str = "",
) -> UploadedFile:
    """Persist an :class:`UploadedFile` row describing the operation.

    Args:
        user_id: Owner id.
        platform: Platform name.
        file_ref: Platform file reference.
        filename: Original file name.
        mime_type: Mime type.
        size: File size in bytes.
        action: The action performed.
        result: The outcome.
        error: Error text when the action failed.

    Returns:
        The saved :class:`UploadedFile`.
    """
    return UploadedFile.objects.create(
        platform=platform,
        user_id=str(user_id),
        file_ref=file_ref[:255],
        filename=filename[:255],
        mime_type=mime_type[:100],
        size=size,
        action=action,
        result_summary=(result.summary if result else "")[:1000],
        error=error[:255],
    )


def help_text() -> str:
    """Build the Persian help message listing every offline tool."""
    lines = ["🧰 ابزارهای آفلاین فایل (بدون نیاز به اینترنت):", ""]
    for action, description in ACTION_HELP.items():
        lines.append(f"• /{action} — {description}")
    lines += [
        "",
        "برای ابزارهای فایل‌محور، فایل را بعد از دستور ارسال کنید.",
        "مثال: فایل را بفرستید و بعد /extract را بزنید.",
    ]
    from config.feature_flags import FEATURE_FLAGS

    if FEATURE_FLAGS.get("URL_UPLOADER"):
        lines += [
            "",
            "🌐 دانلود از لینک:",
            "• /download «لینک مستقیم» — دریافت فایل از اینترنت و ارسال در همین چت",
        ]
    return "\n".join(lines)


__all__ = [
    "ACTION_HELP",
    "OCR_LANGUAGES",
    "CONVERT_TARGETS",
    "MAX_FILE_SIZE",
    "check_size",
    "corrupt_file",
    "human_size",
    "FileAction",
    "FileResult",
    "FileToolError",
    "compress_text",
    "help_text",
    "merge_uploaded",
    "repair_file",
    "run_file_action",
    "run_text_action",
    "save_result",
]

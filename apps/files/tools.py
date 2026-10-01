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
    check_size,
    compress_pdf,
    compress_text,
    convert_text,
    count_chars,
    dedupe_lines,
    extract_text,
    human_size,
    merge_pdfs,
    ocr_image,
    resolve_ocr_language,
    split_pdf,
    to_lower,
    to_upper,
    trim_spaces,
    word_count,
)

logger = logging.getLogger(__name__)

#: Actions that operate on text the user types (no file needed).
TEXT_ACTIONS = {
    FileAction.UPPER: to_upper,
    FileAction.LOWER: to_lower,
    FileAction.TRIM: trim_spaces,
}

#: Help text shown by ``/help`` and the ``/files`` menu.
ACTION_HELP: dict[str, str] = {
    FileAction.EXTRACT: "استخراج متن از PDF یا Word",
    FileAction.WORDCOUNT: "شمارش کلمات و کاراکترها",
    FileAction.CONVERT: "تبدیل فایل به txt/pdf/docx/md/csv",
    FileAction.OCR: "تایپ نوری تصویر — /ocr fa یا /ocr en (نیازمند Tesseract)",
    FileAction.MERGE: "ادغام چند فایل PDF",
    FileAction.SPLIT: "تقسیم PDF به چند بخش",
    FileAction.COMPRESS: "فشرده‌سازی فایل PDF",
    FileAction.UPPER: "بزرگ کردن حروف متن",
    FileAction.LOWER: "کوچک کردن حروف متن",
    FileAction.TRIM: "حذف فاصله‌های اضافه",
    FileAction.COUNT: "شمارش یک عبارت در متن",
    FileAction.DEDUPE: "حذف خطوط تکراری",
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
        return compress_pdf(data)
    if action == FileAction.SPLIT:
        every = int(argument) if argument.strip().isdigit() else 1
        return split_pdf(data, every=every)
    if action == FileAction.MERGE:
        raise FileToolError("برای ادغام باید چند فایل را یکی‌یکی بفرستید.")
    if action == FileAction.CONVERT:
        return convert_text(extract_text(data, filename), argument or "txt")
    if action == FileAction.EXTRACT:
        text = extract_text(data, filename)
        return FileResult(
            text=text,
            summary=f"📄 متن استخراج شد — {len(text.split())} کلمه",
            stats={"words": len(text.split()), "characters": len(text)},
        )
    if action in (
        FileAction.WORDCOUNT,
        FileAction.COUNT,
        FileAction.DEDUPE,
        FileAction.UPPER,
        FileAction.LOWER,
        FileAction.TRIM,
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
    return "\n".join(lines)


__all__ = [
    "ACTION_HELP",
    "OCR_LANGUAGES",
    "CONVERT_TARGETS",
    "MAX_FILE_SIZE",
    "check_size",
    "human_size",
    "FileAction",
    "FileResult",
    "FileToolError",
    "compress_text",
    "help_text",
    "merge_uploaded",
    "run_file_action",
    "run_text_action",
    "save_result",
]

"""File command handlers and the pending-action store.

Both orders of the flow are supported: pick a tool (``/extract`` …) and then
send the file, **or** send the file first and pick the tool from the picker
that appears — the chosen action and the file are remembered in
:class:`PendingAction` until the other half of the pair shows up.

The store uses Django's cache framework (``django.core.cache.cache``) so that
pending actions are shared across gunicorn workers in production (Redis) and
remain local during tests (locmem).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, cast

from django.core.cache import cache
from django.utils import timezone

from config.feature_flags import FEATURE_FLAGS

from .cache import file_digest
from .cache import get as cache_get
from .cache import store as cache_store
from .models import FileAction, UploadedFile
from .progress import Progress
from .services import MAX_FILE_SIZE, FileResult, check_size, human_size
from .tools import FileToolError, help_text, run_file_action, run_text_action, save_result

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)

#: How long a chosen action stays valid (seconds).
PENDING_TTL_SECONDS = 600

#: Longest answer that is still sent inline; anything longer goes out as a
#: ``.txt`` file so a big document is never truncated in the chat.
MAX_INLINE_TEXT = 3500

#: Actions that expect a file upload right after the command.
FILE_ACTIONS = {
    FileAction.EXTRACT,
    FileAction.CONVERT,
    FileAction.OCR,
    FileAction.MERGE,
    FileAction.SPLIT,
    FileAction.COMPRESS,
    FileAction.IMG2PDF,
    FileAction.PDF2IMG,
    FileAction.RESIZE,
    FileAction.COMPRESS_IMG,
    FileAction.PDF_LOCK,
    FileAction.PDF_UNLOCK,
    FileAction.PDF_WATERMARK,
    FileAction.PDF_ROTATE,
    FileAction.PDF_DELETE_PAGES,
    FileAction.PDF_EXTRACT_PAGES,
    FileAction.ARCHIVE_LOCK,
    FileAction.ARCHIVE_UNLOCK,
    FileAction.IMG_WATERMARK,
    FileAction.STEG_HIDE,
    FileAction.STEG_REVEAL,
    # --- special (universal file suite) -----------------------------------
    FileAction.CORRUPT,
    FileAction.REPAIR,
    # --- project & document utilities -------------------------------------
    FileAction.PDF_IMAGES,
    FileAction.ZIP,
    FileAction.UNZIP,
    FileAction.PROJECT,
    FileAction.BATCH_RENAME,
}

#: File actions that are useless without one more detail typed by the user
#: (a password, a size, page numbers). The upload always comes first — the
#: detail belongs to a file that has to exist before it means anything — and
#: the detail is collected afterwards (stage ``argument``).
NEEDS_ARGUMENT = {
    FileAction.RESIZE,
    FileAction.PDF_LOCK,
    FileAction.PDF_UNLOCK,
    FileAction.PDF_WATERMARK,
    FileAction.PDF_DELETE_PAGES,
    FileAction.PDF_EXTRACT_PAGES,
    FileAction.ARCHIVE_LOCK,
    FileAction.ARCHIVE_UNLOCK,
    FileAction.IMG_WATERMARK,
    FileAction.STEG_HIDE,
}

#: Prompt shown once the file is in and the argument of :data:`NEEDS_ARGUMENT`
#: (a password, a size, page numbers) is what is still missing.
ARGUMENT_PROMPTS: dict[str, str] = {
    str(FileAction.RESIZE): "🎛 چه ابعادی می‌خواهید؟ مثلاً 800x600 یا فقط 800:",
    str(FileAction.PDF_LOCK): "🔑 رمز عبور دلخواه را بفرستید (مثلاً رمز_من):",
    str(FileAction.PDF_UNLOCK): "🔑 رمز عبور فعلی فایل را بفرستید:",
    str(FileAction.PDF_WATERMARK): "💧 متن واترمارک را بفرستید (مثلاً DRAFT):",
    str(FileAction.PDF_DELETE_PAGES): "🗑 کدام صفحات حذف شوند؟ مثلاً 1-3,5:",
    str(FileAction.PDF_EXTRACT_PAGES): "✂️ کدام صفحات نگه داشته شوند؟ مثلاً 1-3:",
    str(FileAction.ARCHIVE_LOCK): "🔑 رمز عبور فایل را بفرستید (مثلاً رمز_من):",
    str(FileAction.ARCHIVE_UNLOCK): "🔑 رمز عبور آرشیو را بفرستید:",
    str(FileAction.IMG_WATERMARK): "💧 متن واترمارک عکس را بفرستید (مثلاً نمونه):",
    str(FileAction.STEG_HIDE): "🕵️ چه متنی داخل عکس مخفی شود؟",
}

#: Text actions that are happy with either a message or a file.
TEXT_ACTIONS = {
    FileAction.UPPER,
    FileAction.LOWER,
    FileAction.TRIM,
    FileAction.WORDCOUNT,
    FileAction.COUNT,
    FileAction.DEDUPE,
}


class PendingAction(NamedTuple):
    """What the bot remembers about the tool the user just chose.

    Attributes:
        action: Action id (``extract`` …); empty while only a file waits.
        argument: Command argument (``pdf``, the ``/count`` needle, …).
        stage: ``ready``, ``needle`` (waiting for the needle), ``argument``
            (the file is in and the tool waits for its password/size) or
            ``file`` (a file arrived first and is waiting for a tool).
        file_id: Platform reference of a file that already arrived.
        file_name: Its name, as reported by the platform.
        mime_type: Its mime type.
        size: Its size in bytes, when known.
        platform: Platform the user is chatting on.
        chat_id: Chat the answer must go to.
        message_id: Message carrying the file (kept for edit-in-place).
        handle: Short callback reference — the ``UploadedFile`` row id the
            ``filetool:`` buttons point at, so they survive a worker restart.
    """

    action: str
    argument: str = ""
    stage: str = "ready"
    file_id: str = ""
    file_name: str = ""
    mime_type: str = ""
    size: int = 0
    platform: str = ""
    chat_id: str = ""
    message_id: str = ""
    handle: str = ""


class PendingActionStore:
    """Cache-backed store of "user X chose action Y" shared across workers.

    Uses Django's cache framework (``django.core.cache.cache``) so that pending
    actions are visible to all gunicorn workers in production (Redis) and
    during tests (locmem).

    A pending action is a :class:`PendingAction`. In the file-first flow it
    also carries the file that arrived before any tool was chosen, so the next
    tool — glass button, menu label or ``/command`` — runs on that file instead
    of asking for it again. When this process never saw the upload (another
    gunicorn worker did), the receipt row in the database is used instead —
    see :func:`_stored_file`.

    Also keeps the uploaded parts of a ``/merge`` batch.
    """

    #: Stages of a pending action.
    STAGE_READY = "ready"
    STAGE_NEEDLE = "needle"
    #: A file is stored and waits for the tool the user picks next.
    STAGE_FILE = "file"
    #: A file arrived for ``/convert`` and waits for the target format.
    STAGE_FORMAT = "format"
    #: The file is already here and the tool waits for its one extra detail
    #: (a password, a size, page numbers) — the *file* always comes first.
    STAGE_ARGUMENT = "argument"

    #: Cache key prefix for pending actions.
    _CACHE_PREFIX = "pending_action:"
    #: Cache key prefix for merge parts.
    _MERGE_PREFIX = "merge_parts:"
    #: Cache key prefix for notification tracking.
    _NOTIFIED_PREFIX = "notified:"

    @classmethod
    def _key(cls, platform: str, user_id: str) -> str:
        return f"{cls._CACHE_PREFIX}{platform}:{user_id}"

    @classmethod
    def _merge_key(cls, platform: str, user_id: str) -> str:
        return f"{cls._MERGE_PREFIX}{platform}:{user_id}"

    @classmethod
    def _notified_key(cls, platform: str, user_id: str) -> str:
        return f"{cls._NOTIFIED_PREFIX}{platform}:{user_id}"

    @classmethod
    def set(
        cls,
        platform: str,
        user_id: str,
        action: str,
        argument: str = "",
        stage: str = STAGE_READY,
        *,
        file_id: str = "",
        file_name: str = "",
        mime_type: str = "",
        size: int = 0,
        chat_id: str = "",
        message_id: str = "",
        handle: str = "",
    ) -> None:
        """Remember the action a user just chose (and any file already sent)."""
        data = {
            "action": str(action),
            "argument": argument,
            "stage": stage,
            "file_id": file_id,
            "file_name": file_name,
            "mime_type": mime_type,
            "size": size,
            "platform": platform,
            "chat_id": chat_id,
            "message_id": message_id,
            "handle": handle,
        }
        cache.set(cls._key(platform, user_id), data, PENDING_TTL_SECONDS)
        # Clear notification flag when a new action is set
        cache.delete(cls._notified_key(platform, user_id))

    @classmethod
    def pop(cls, platform: str, user_id: str) -> PendingAction | None:
        """Return and forget the pending action."""
        key = cls._key(platform, user_id)
        data = cache.get(key)
        if data is None:
            return None
        cache.delete(key)
        cache.delete(cls._notified_key(platform, user_id))
        return PendingAction(**data)

    @classmethod
    def get(cls, platform: str, user_id: str) -> PendingAction | None:
        """Return the pending action without forgetting it."""
        data = cache.get(cls._key(platform, user_id))
        if data is None:
            return None
        return PendingAction(**data)

    @classmethod
    def notify_once(cls, platform: str, user_id: str) -> bool:
        """Return ``True`` only the first time this user is asked for a file."""
        key = cls._notified_key(platform, user_id)
        if cache.get(key):
            return False
        cache.set(key, True, PENDING_TTL_SECONDS)
        return True

    @classmethod
    def clear(cls, platform: str, user_id: str) -> None:
        """Clear the pending action for a specific user."""
        cache.delete(cls._key(platform, user_id))
        cache.delete(cls._notified_key(platform, user_id))
        cache.delete(cls._merge_key(platform, user_id))

    @classmethod
    def clear_all(cls) -> None:
        """Forget every pending action, merge batch and pending hint for tests.

        In production with Redis, a full cache flush or pattern-based deletion
        would be needed. For tests using locmem cache, we clear the entire
        cache which is safe since tests run in isolation.
        """
        cache.clear()

    @classmethod
    def add_merge_part(cls, platform: str, user_id: str, part: tuple[str, bytes]) -> None:
        """Store one uploaded PDF for a pending ``/merge``."""
        key = cls._merge_key(platform, user_id)
        parts = cache.get(key, [])
        parts.append(part)
        cache.set(key, parts, PENDING_TTL_SECONDS)

    @classmethod
    def merge_count(cls, platform: str, user_id: str) -> int:
        """Number of files collected for a ``/merge``."""
        return len(cache.get(cls._merge_key(platform, user_id), []))

    @classmethod
    def pop_merge_parts(cls, platform: str, user_id: str) -> list[tuple[str, bytes]]:
        """Return and clear the collected ``/merge`` files."""
        key = cls._merge_key(platform, user_id)
        parts = cache.get(key, [])
        cache.delete(key)
        return parts


def _supports_progress(connector) -> bool:
    """Whether the connector can stream download percentages.

    Args:
        connector: The platform connector in use.

    Returns:
        ``True`` when ``download_file`` accepts a ``progress_cb`` argument.
    """
    import inspect

    try:
        return "progress_cb" in inspect.signature(connector.download_file).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic callables
        return False


def _download(
    handler: CommandHandler,
    file_ref: str,
    progress: Progress | None = None,
) -> tuple[bytes, str, str]:
    """Download an uploaded file through the platform connector.

    When the connector supports it and a status message is attached, the body
    is streamed and every 10 % of it is pushed to the progress message — that
    is the live ⬇️ percentage.

    Args:
        handler: Command handler (provides the platform name).
        file_ref: Platform file reference.
        progress: Status message to report the download on, when available.

    Returns:
        ``(bytes, filename, mime_type)``.

    Raises:
        FileToolError: If the download fails.
    """
    from apps.platforms.registry import get_connector

    progress_cb = None
    if progress is not None and FEATURE_FLAGS["REALTIME_PROGRESS"]:
        progress_cb = lambda percent, received, total: progress.download_progress(  # noqa: E731
            percent, received, total
        )
    try:
        connector = get_connector(handler.platform_name)
        if progress_cb is not None and _supports_progress(connector):
            # The streaming overload is a connector extra the base class does
            # not declare; ``_supports_progress`` verified it is there.
            platform_file = connector.download_file(
                file_ref, progress_cb=progress_cb  # type: ignore[call-arg]
            )
        else:
            platform_file = connector.download_file(file_ref)
    except Exception as exc:
        raise FileToolError(f"دریافت فایل ممکن نشد: {exc}") from exc
    return platform_file.content, platform_file.filename, platform_file.mime_type


def _safe_upload_name(name: str) -> str:
    """Strip everything but letters, digits, dots and dashes from a filename.

    Args:
        name: The original (possibly hostile) file name.

    Returns:
        A name that cannot escape ``media/uploads/``.
    """
    import re

    cleaned = re.sub(r"[^\w.\-]+", "_", name or "file", flags=re.UNICODE).strip("._")
    return (cleaned or "file")[:120]


def _track_temp(handler: CommandHandler, user_id: str, name: str, data: bytes, file_ref: str = ""):
    """Park the download on disk so the run can be cleaned up deterministically.

    The copy has two jobs: it is deleted the moment the result is uploaded
    (the normal path), and it lets a follow-up button run on the same bytes
    without downloading them from the platform all over again.

    Args:
        handler: Command handler (provides the platform name).
        user_id: Owner of the upload.
        name: Original file name.
        data: The downloaded bytes.
        file_ref: Platform file reference, so the copy can be found again.

    Returns:
        The :class:`apps.files.models.TempFile` row, or ``None`` when cleanup
        is switched off or writing failed (a copy of the file is a
        convenience, never a reason to fail the run).
    """
    if not FEATURE_FLAGS["FILE_CLEANUP"]:
        return None
    try:
        from uuid import uuid4

        from .models import TempFile
        from .services import uploads_dir

        path = uploads_dir() / f"{uuid4().hex[:10]}_{_safe_upload_name(name)}"
        path.write_bytes(data)
        return TempFile.objects.create(
            path=str(path),
            user_id=str(user_id),
            platform=handler.platform_name,
            file_ref=(file_ref or "")[:255],
        )
    except Exception:  # pragma: no cover - disk full, read-only volume, ...
        logger.debug("Could not park the download for cleanup", exc_info=True)
        return None


def _parked_copy(platform: str, user_id: str, file_ref: str) -> tuple[bytes | None, object | None]:
    """Read back a parked upload instead of downloading it a second time.

    Args:
        platform: Platform name.
        user_id: Owner of the upload.
        file_ref: Platform file reference the parked copy was saved under.

    Returns:
        ``(bytes, row)`` when the copy is still on disk, ``(None, None)``
        otherwise (the caller then falls back to a fresh download).
    """
    if not file_ref or not FEATURE_FLAGS["FILE_CLEANUP"]:
        return None, None
    from .models import TempFile

    try:
        rows = TempFile.objects.filter(
            platform=platform,
            user_id=str(user_id),
            file_ref=file_ref[:255],
            deleted_at__isnull=True,
        ).order_by("-created_at")[:3]
    except Exception:  # pragma: no cover - a lookup must never break a run
        logger.debug("Could not look up the parked copy", exc_info=True)
        return None, None
    for row in rows:
        if not row.path:
            continue
        try:
            path = Path(row.path)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            continue
        if not path.is_file():
            continue
        try:
            return path.read_bytes(), row
        except OSError as exc:
            logger.warning("Failed to read %s: %s", path, exc)
    return None, None


def _finish_temp(row, error: str = "", result_path: str = "") -> None:
    """Close a temporary-file row **and delete its bytes right now**.

    Called as soon as the result has been uploaded — and just as importantly
    when the run failed, because a file that failed is as disposable as one
    that succeeded. The 3-hour cron is only the safety net for a crash in
    between; :attr:`apps.files.models.TempFile.deleted_at` records that the
    bytes are gone so the sweep can drop the row too.

    Args:
        row: The row returned by :func:`_track_temp`, or ``None``.
        error: Error text when the run failed; empty marks it processed.
        result_path: Extra output file to remove alongside the parked input.
    """
    if row is None or row.deleted_at is not None:
        return
    from .services import cleanup_temp_file

    removed = cleanup_temp_file(row.path)
    if result_path:
        cleanup_temp_file(result_path)
    try:
        row.error = (error or "")[:255]
        row.processed = not error
        if removed:
            row.deleted_at = timezone.now()
        row.save(update_fields=["processed", "error", "deleted_at"])
    except Exception:  # pragma: no cover - the row is cleaned up regardless
        logger.debug("Could not close the temporary-file row", exc_info=True)


def _remember_result_path(row, path: str) -> None:
    """Record where a run's output file landed, so the sweep can remove it.

    Args:
        row: The :func:`_track_temp` row (``None`` when cleanup is off).
        path: Absolute path of the file written for this run (may be empty —
            most tools keep their result in memory and never touch the disk).
    """
    if row is None or not path:
        return
    try:
        row.result_path = path[:500]
        row.save(update_fields=["result_path"])
    except Exception:  # pragma: no cover - the sweep works without it
        logger.debug("Could not record the result path", exc_info=True)


def _prompt(
    handler: CommandHandler,
    chat_id: str,
    text: str,
    markup: dict | None = None,
    screen: str | None = None,
) -> None:
    """Send a prompt carrying an inline keyboard.

    Falls back to a plain message when the keyboard cannot be delivered.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        text: Prompt text.
        markup: Explicit keyboard; ``None`` shows the file-tools menu.
        screen: Screen whose keyboard to use when ``markup`` is ``None``.
    """
    from apps.bridge import keyboards as kb

    handler.send_screen(chat_id, text, screen or kb.FILES, markup=markup)


def _ask(handler: CommandHandler, chat_id: str, text: str) -> None:
    """Send the prompt that waits for the user's file or text — bare.

    Deliberately **no** inline buttons: the hard keyboard at the bottom of the
    chat already carries the way back, and a glass row here would outlive the
    state it belongs to the moment the user sends the file.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        text: Prompt text.
    """
    handler.send_message(chat_id, text)


@dataclass(frozen=True)
class StoredFile:
    """A file the user already sent, waiting for the tool they pick next.

    Attributes:
        file_ref: Platform reference used to download it again.
        filename: Name reported when it arrived.
        mime_type: Its mime type.
        size: Size in bytes, when known.
        handle: Short callback reference (the ``UploadedFile`` row id).
    """

    file_ref: str
    filename: str = ""
    mime_type: str = ""
    size: int = 0
    handle: str = ""


def _fresh_receipt(platform: str, user_id: str) -> UploadedFile | None:
    """The newest row, when it is still an unused "file received" receipt.

    The receipt is shared through the database on purpose: the upload may have
    landed on another gunicorn worker, whose in-memory store this one cannot
    see, and the user still expects ``/extract`` to run on it.

    Requiring the row to be the **newest** one is what keeps it honest: as soon
    as any tool ran (a row with an ``action`` is written then) or a newer
    upload replaced the file, the old receipt stops being "the stored file" —
    but its buttons keep working, because they resolve the row by id.

    Args:
        platform: Platform name.
        user_id: User id.

    Returns:
        The row, or ``None`` when nothing current was found.
    """
    since = timezone.now() - timedelta(seconds=PENDING_TTL_SECONDS)
    try:
        row = (
            UploadedFile.objects.filter(
                platform=platform,
                user_id=str(user_id),
                created_at__gte=since,
            )
            .order_by("-created_at")
            .first()
        )
    except Exception:  # pragma: no cover - a lookup must never break a command
        logger.debug("Receipt lookup failed", exc_info=True)
        return None
    if row is None or row.action or not row.file_ref:
        return None
    return row


def _stored_file(handler: CommandHandler, user_id: str) -> StoredFile | None:
    """Return the file this user sent that no tool has consumed yet.

    Args:
        handler: Command handler (provides the platform name).
        user_id: User id.

    Returns:
        The stored file, or ``None`` when the user has to send one.
    """
    pending = PendingActionStore.get(handler.platform_name, user_id)
    if pending is not None and pending.file_id:
        return StoredFile(
            file_ref=pending.file_id,
            filename=pending.file_name,
            mime_type=pending.mime_type,
            size=pending.size,
            handle=pending.handle,
        )
    row = _fresh_receipt(handler.platform_name, user_id)
    if row is None or not row.file_ref:
        return None
    return StoredFile(
        file_ref=row.file_ref,
        filename=row.filename,
        mime_type=row.mime_type,
        size=int(row.size or 0),
        handle=str(row.pk),
    )


def _arm(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    action: str,
    argument: str = "",
    stage: str = PendingActionStore.STAGE_READY,
    stored: StoredFile | None = None,
) -> None:
    """Arm a tool, carrying over a file the user already sent.

    Args:
        handler: Command handler.
        chat_id: Chat id to answer in.
        user_id: User id.
        action: Action id to arm.
        argument: Command argument.
        stage: New stage of the pending action.
        stored: Pre-resolved stored file. If not provided, it will be looked up
            via :func:`_stored_file`.
    """
    if stored is None:
        stored = _stored_file(handler, user_id)
    PendingActionStore.set(
        handler.platform_name,
        user_id,
        action,
        argument,
        stage,
        file_id=stored.file_ref if stored else "",
        file_name=stored.filename if stored else "",
        mime_type=stored.mime_type if stored else "",
        size=stored.size if stored else 0,
        chat_id=chat_id,
        handle=stored.handle if stored else "",
    )


def _receipt_text(name: str, size: int = 0, replaced: str = "") -> str:
    """Build the "file received" message that carries the tool picker.

    Args:
        name: File name to show.
        size: Size in bytes; ``0`` omits it.
        replaced: Name of a previous file that this one replaces, if any.

    Returns:
        The Persian receipt text.
    """
    line = f"📥 فایل دریافت شد: {name}"
    if size:
        line += f" ({human_size(size)})"
    lines = [line]
    if replaced and replaced != name:
        lines.append(f"⚠️ فایل قبلی «{replaced}» جایگزین شد.")
    lines.append("")
    lines.append("یک ابزار انتخاب کن:")
    return "\n".join(lines)


#: Action id → the "send me a file" hint shown before the upload.
_FILE_HINTS: dict[str, str] = {
    str(FileAction.EXTRACT): "📄 برای «استخراج متن» یک فایل PDF/DOCX/TXT بفرست.",
    str(FileAction.CONVERT): "📄 برای «تبدیل» یک فایل PDF/DOCX/TXT یا تصویر بفرست.",
    str(FileAction.SPLIT): "📄 برای «تقسیم» یک فایل PDF بفرست.",
    str(FileAction.COMPRESS): "📄 برای «فشرده‌سازی» یک فایل PDF بفرست.",
    str(FileAction.OCR): "🔍 برای «تایپ نوری» یک تصویر بفرست.",
    str(FileAction.MERGE): (
        "🧩 برای «ادغام» چند فایل PDF را یکی‌یکی بفرستید و در پایان /merge را بزنید."
    ),
    str(FileAction.IMG2PDF): "🖼️ برای «عکس به PDF» یک تصویر بفرست.",
    str(FileAction.PDF2IMG): "🖼️ برای «PDF به عکس» یک فایل PDF بفرست.",
    str(FileAction.RESIZE): "🎛 برای «تغییر اندازه» یک تصویر بفرست.",
    str(FileAction.COMPRESS_IMG): "🗜️ برای «فشرده‌سازی عکس» یک تصویر بفرست.",
    str(FileAction.PDF_LOCK): "🔒 برای «قفل PDF» یک فایل PDF بفرست.",
    str(FileAction.PDF_UNLOCK): "🔓 برای «باز کردن قفل» یک فایل PDF قفل‌دار بفرست.",
    str(FileAction.PDF_WATERMARK): "💧 برای «واترمارک» یک فایل PDF بفرست.",
    str(FileAction.PDF_ROTATE): "🔄 برای «چرخاندن صفحات» یک فایل PDF بفرست.",
    str(FileAction.PDF_DELETE_PAGES): "🗑 برای «حذف صفحات» یک فایل PDF بفرست.",
    str(FileAction.PDF_EXTRACT_PAGES): "✂️ برای «استخراج صفحات» یک فایل PDF بفرست.",
    str(FileAction.CORRUPT): "🔥 برای «خراب‌کردن فایل» فایل مورد نظر را بفرست.",
    str(FileAction.REPAIR): "🩹 برای «ترمیم فایل» فایل خراب‌شده (PDF یا ZIP) را بفرست.",
}


def _file_hint(action: str) -> str:
    """The prompt shown while a tool waits for its file.

    Args:
        action: Action id.

    Returns:
        The Persian hint for that tool.
    """
    return _FILE_HINTS.get(action, "📎 فایل مورد نظر را ارسال کنید.")


def handle_files_help(handler: CommandHandler, chat_id: str, _user_id: str, _cmd: str) -> None:
    """``/files`` — list every offline tool."""
    _prompt(handler, chat_id, help_text())


#: Menu button label → action id. Mirrors ``files_ikb()`` in
#: :mod:`apps.bridge.keyboards`; ``test_every_menu_label_matches_the_keyboard``
#: fails when a button is renamed on either side.
MENU_LABELS: dict[str, str] = {
    # --- PDF ------------------------------------------------------------
    "📄 استخراج متن": str(FileAction.EXTRACT),
    "🔄 تبدیل": str(FileAction.CONVERT),
    "🧩 ادغام": str(FileAction.MERGE),
    "✂️ تقسیم": str(FileAction.SPLIT),
    "🗜 فشرده‌سازی": str(FileAction.COMPRESS),
    "🔒 قفل PDF": str(FileAction.PDF_LOCK),
    "🔓 باز کردن قفل": str(FileAction.PDF_UNLOCK),
    "💧 واترمارک": str(FileAction.PDF_WATERMARK),
    "🔄 چرخاندن صفحات": str(FileAction.PDF_ROTATE),
    "🗑 حذف صفحات": str(FileAction.PDF_DELETE_PAGES),
    "✂️ استخراج صفحات": str(FileAction.PDF_EXTRACT_PAGES),
    # --- images ---------------------------------------------------------
    "🖼️ عکس به PDF": str(FileAction.IMG2PDF),
    "🖼️ PDF به عکس": str(FileAction.PDF2IMG),
    "🎛 تغییر اندازه": str(FileAction.RESIZE),
    "🗜️ فشرده‌سازی عکس": str(FileAction.COMPRESS_IMG),
    "🔍 تایپ نوری (OCR)": str(FileAction.OCR),
    # --- text -----------------------------------------------------------
    "🔢 شمارش کلمات": str(FileAction.WORDCOUNT),
    "🔢 شمارش عبارت": str(FileAction.COUNT),
    "🧹 حذف تکراری": str(FileAction.DEDUPE),
    "✂️ حذف فاصله": str(FileAction.TRIM),
    "🔠 بزرگ": str(FileAction.UPPER),
    "🔡 کوچک": str(FileAction.LOWER),
    "🔤 مرتب‌سازی خطوط": str(FileAction.SORT_LINES),
    "✏️ تصحیح حروف فارسی": str(FileAction.FIX_PERSIAN),
    "🔢 شماره‌گذاری خطوط": str(FileAction.ADD_NUMBERS),
    "↩️ وارونه‌سازی متن": str(FileAction.REVERSE_TEXT),
    # --- special (universal file suite) -----------------------------------
    "🔥 خراب‌کردن فایل": str(FileAction.CORRUPT),
    "🩹 ترمیم فایل": str(FileAction.REPAIR),
    # --- protection / hiding -------------------------------------------
    "🔒 قفل فایل": str(FileAction.ARCHIVE_LOCK),
    "🔓 باز کردن قفل فایل": str(FileAction.ARCHIVE_UNLOCK),
    "💧 واترمارک عکس": str(FileAction.IMG_WATERMARK),
    "🕵️ متن مخفی": str(FileAction.STEG_HIDE),
    "👁 استخراج متن مخفی": str(FileAction.STEG_REVEAL),
}


def _normalize_label(text: str) -> str:
    """Reduce a label to comparable text (no emoji, punctuation or ZWNJ).

    Args:
        text: Raw label or command typed by the user.

    Returns:
        The normalised string, e.g. ``"تایپ نوری ocr"``.
    """
    cleaned = text.replace("\u200c", " ").strip().lower()
    cleaned = "".join(ch for ch in cleaned if ch.isalnum() or ch.isspace())
    return " ".join(cleaned.split())


#: Normalised label (and bare action id) → action id.
_ACTIONS_BY_LABEL: dict[str, str] = {
    _normalize_label(label): action for label, action in MENU_LABELS.items()
}
for _action in MENU_LABELS.values():
    _ACTIONS_BY_LABEL.setdefault(_normalize_label(_action), _action)


def resolve_action(text: str) -> tuple[str, str] | None:
    """Turn a menu label, a bare action name or a ``/command`` into an action.

    The file menu is a keyboard of Persian labels (``📄 استخراج متن``), which
    arrive as plain text — there is no command to dispatch them, so the label
    itself has to select the tool.

    Args:
        text: Message text, e.g. a tapped button label or ``/extract pdf``.

    Returns:
        ``(action, argument)`` when the text selects one of the file tools,
        otherwise ``None``.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("/"):
        command, _, argument = raw.partition(" ")
        action = _ACTIONS_BY_LABEL.get(_normalize_label(command.lstrip("/")))
        return (action, argument.strip()) if action else None
    action = _ACTIONS_BY_LABEL.get(_normalize_label(raw))
    return (action, "") if action else None


def handle_menu_label(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Start a tool when the user taps (or types) one of its menu labels.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: Caller id.
        text: The tapped label, e.g. ``📄 استخراج متن``.

    Returns:
        ``True`` when the text selected a tool and its flow started.
    """
    picked = resolve_action(text)
    if picked is None:
        return False
    action, argument = picked
    # Reuse the command path so prompts and keyboard stay identical.
    handle_file_action(handler, chat_id, user_id, f"/{action} {argument}".rstrip())
    return True


def _action_name(action: str) -> str:
    """Persian name of an action id (``extract`` → ``استخراج متن``)."""
    try:
        return str(FileAction(action).label)
    except ValueError:  # pragma: no cover - unknown action id
        return action


def handle_file_action(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """Handle one of the offline file/text commands.

    Both orders work: a tool started first waits for the upload, while a file
    that arrived first is already stored — so the tool runs on it right away
    instead of asking the user to send it again.

    Tools that need one extra detail (:data:`NEEDS_ARGUMENT`) always collect
    the **file first** and the detail second: with no file yet the upload is
    requested, with a file already stored the detail is asked for and the run
    happens on the next message.
    """
    action, _, argument = cmd.strip().partition(" ")
    action = action.lstrip("/").strip().lower()
    argument = argument.strip()

    if action == FileAction.MERGE and PendingActionStore.merge_count(
        handler.platform_name, user_id
    ):
        handle_merge_finalize(handler, chat_id, user_id, cmd)
        return

    # A file the user already sent: every tool below prefers it over asking.
    stored = _stored_file(handler, user_id)

    if action in {FileAction.UPPER, FileAction.LOWER, FileAction.TRIM} and not argument:
        if stored is not None:
            _run_stored(handler, chat_id, user_id, action, "", stored)
            return
        _arm(handler, chat_id, user_id, action)
        _ask(handler, chat_id, "✍️ متن خود را بفرستید تا پردازش شود:")
        return

    if action in TEXT_ACTIONS:
        if not argument:
            if action == FileAction.COUNT:
                # A menu button carries no needle: ask for it first, then the
                # text (or file) that will be searched. The stored file is kept
                # so the needle round-trip does not lose it.
                _arm(handler, chat_id, user_id, action, "", PendingActionStore.STAGE_NEEDLE)
                _ask(handler, chat_id, "✍️ چه عبارتی را می‌خواهید بشمارید؟")
                return
            if stored is not None:
                _run_stored(handler, chat_id, user_id, action, "", stored)
                return
            _arm(handler, chat_id, user_id, action)
            _ask(handler, chat_id, "✍️ متن خود را بفرستید:")
            return
        # ``/count <needle> <text>`` — the first word is what we look for.
        if action == FileAction.COUNT:
            needle, _, rest = argument.partition(" ")
            if not rest:
                _arm(handler, chat_id, user_id, action, needle)
                _ask(
                    handler,
                    chat_id,
                    f"✍️ متنی که می‌خواهید «{needle}» در آن شمرده شود را بفرستید:",
                )
                return
            _run_text(handler, chat_id, user_id, action, rest.strip(), needle)
            return
        _run_text(handler, chat_id, user_id, action, argument)
        return

    if action in FILE_ACTIONS:
        if not argument and action in NEEDS_ARGUMENT:
            # The tool cannot run blind — it needs one more detail (a password,
            # a size). The **file** always comes first: asking for a password
            # while there is no file to apply it to left users in a prompt
            # loop (password asked → file arrives → run fails → prompt again).
            if stored is None:
                _arm(handler, chat_id, user_id, action, "", PendingActionStore.STAGE_READY)
                _ask(handler, chat_id, _file_hint(action))
                return
            # The file is already here: only the detail is missing, so it is
            # asked for right away and the run happens on the next message.
            _arm(handler, chat_id, user_id, action, "", PendingActionStore.STAGE_ARGUMENT)
            _ask(
                handler,
                chat_id,
                ARGUMENT_PROMPTS.get(str(action), "✍️ مورد نیاز را بفرستید:"),
            )
            return
        if stored is not None:
            # The file is already here — run the tool, do not ask again.
            _run_stored(handler, chat_id, user_id, action, argument, stored)
            return
        _arm(handler, chat_id, user_id, action, argument)
        _ask(handler, chat_id, _file_hint(action))
        return

    _prompt(handler, chat_id, help_text())


def _run_stored(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    action: str,
    argument: str,
    stored: StoredFile,
) -> None:
    """Load a file the user already sent and run ``action`` on it.

    The parked copy written by :func:`_track_temp` is preferred over a second
    download: the bytes are still on disk from the moment the file arrived, so
    a pressed button gets its answer without another round trip to Telegram.

    Args:
        handler: Command handler.
        chat_id: Chat id to answer in.
        user_id: User id.
        action: Action id to run.
        argument: Command argument.
        stored: The stored file.
    """
    progress = Progress(
        platform=handler.platform_name,
        chat_id=str(chat_id),
        title=f"پردازش {stored.filename or 'file'}",
    )
    progress.start(filename=stored.filename, size=stored.size)
    downloaded_name = ""
    downloaded_mime = ""
    parked, temp = _parked_copy(handler.platform_name, user_id, stored.file_ref)
    if parked is not None:
        data = parked
        # Nothing is downloaded: stage 1 still has to be closed, or the bar
        # would sit at 0 % forever.
        progress.download_finished()
    else:
        try:
            data, downloaded_name, downloaded_mime = _download(
                handler, stored.file_ref, progress=progress
            )
        except FileToolError as exc:
            progress.fail(str(exc))
            return
        # Stage 1 is over: close the bar at 100 % (live streams already did).
        progress.download_finished()
        temp = _track_temp(
            handler,
            user_id,
            stored.filename or downloaded_name or "file",
            data,
            file_ref=stored.file_ref,
        )
    # Only now is the file really consumed: a failed download keeps it stored.
    PendingActionStore.pop(handler.platform_name, user_id)
    _process(
        handler,
        chat_id,
        user_id,
        action=action,
        argument=argument,
        file_ref=stored.file_ref,
        name=stored.filename or downloaded_name or "file",
        mime_type=stored.mime_type or downloaded_mime or "application/octet-stream",
        data=data,
        progress=progress,
        temp=temp,
    )


def _run_tool(action: str, data: bytes, name: str, argument: str) -> FileResult:
    """Execute one file tool, off the request thread when the flag is on.

    With ``FILE_TOOLS_SUITE`` enabled the run goes through the bounded worker
    pool of :mod:`apps.files.executor` (concurrent runs stay bounded and a
    stuck tool is reported instead of pinning a gunicorn worker forever).
    Flag off keeps the historical in-thread call verbatim.

    Args:
        action: Action id to run.
        data: Source bytes.
        name: Source file name.
        argument: Command argument.

    Returns:
        The tool :class:`~apps.files.services.FileResult`.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["FILE_TOOLS_SUITE"]:
        # [DISABLED:FILE_TOOLS_SUITE] synchronous execution on the request
        # thread. Re-enable: FEATURE_FILE_TOOLS_SUITE=true
        return run_file_action(action, data, name, argument)
    from .executor import run_tool
    from .services import FileResult

    return cast(FileResult, run_tool(run_file_action, action, data, name, argument))


def _throttle_text_action(handler: CommandHandler, chat_id: str, user_id: str) -> bool:
    """Apply the per-user window to a text-only tool run.

    Args:
        handler: Command handler.
        chat_id: Chat the answer goes to.
        user_id: User id.

    Returns:
        ``True`` when the run must be skipped (the notice was already sent).
    """
    from apps.core import ratelimit

    key = ratelimit.key_for(handler.platform_name, user_id)
    if ratelimit.check("file", key).allowed:
        return False
    handler.send_message(chat_id, ratelimit.NOTICE)
    return True


def _run_text(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    action: str,
    text: str,
    argument: str = "",
) -> None:
    """Execute a text action and send the result (never raises)."""
    if _throttle_text_action(handler, chat_id, user_id):
        return
    try:
        result = run_text_action(action, text, argument)
    except FileToolError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        return
    except Exception as exc:  # pragma: no cover - unexpected tool failure
        logger.exception("Text action %s failed", action)
        handler.send_message(chat_id, f"⚠️ خطا در پردازش متن: {exc}")
        return
    save_result(
        user_id=user_id,
        platform=handler.platform_name,
        file_ref="",
        filename="(text)",
        mime_type="text/plain",
        size=len(text),
        action=action,
        result=result,
    )
    body = (
        result.text if len(result.text) <= MAX_INLINE_TEXT else result.text[:MAX_INLINE_TEXT] + " …"
    )
    handler.send_message(chat_id, f"{result.summary}\n\n{body}")


def handle_plain_text(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Run a pending text action when the user sends plain text.

    Also keeps the conversation honest while a tool waits: the needle of a
    button-started ``/count`` is collected here, a detail (a password, a size)
    for an armed file tool runs the tool on the file already received, and a
    file that was asked for is requested again instead of leaving the message
    unanswered.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        text: The message text.

    Returns:
        ``True`` when a pending action consumed the message.
    """
    pending = PendingActionStore.get(handler.platform_name, user_id)
    if pending is None:
        return False
    action, argument, stage = pending.action, pending.argument, pending.stage

    # A file arrived first and no tool was chosen yet: the picker is the answer.
    if stage == PendingActionStore.STAGE_FILE:
        if PendingActionStore.notify_once(handler.platform_name, user_id):
            from apps.bridge import keyboards as kb

            handler.send_screen(
                chat_id,
                _receipt_text(pending.file_name or "file", pending.size),
                kb.FILES,
                markup=kb.file_tools_ikb(pending.handle),
            )
        return True

    # ``/convert`` waits for a target format, not for a sentence.
    if stage == PendingActionStore.STAGE_FORMAT:
        if PendingActionStore.notify_once(handler.platform_name, user_id):
            handler.send_message(
                chat_id,
                "👆 یکی از دکمه‌های فرمت مقصد را بزنید (مثلاً 📄 PDF → TXT).",
            )
        return True

    # The file is in and this message is the detail the tool was waiting for:
    # the password of a PDF, the size of a resize, the page range …
    if stage == PendingActionStore.STAGE_ARGUMENT:
        detail = text.strip()
        if not detail:
            return False
        stored_now = _stored_file(handler, user_id)
        if stored_now is None:
            # The receipt expired between the two steps: the upload has to
            # come again before a password means anything.
            _arm(handler, chat_id, user_id, action, "", PendingActionStore.STAGE_READY)
            _ask(handler, chat_id, _file_hint(action))
            return True
        PendingActionStore.pop(handler.platform_name, user_id)
        _run_stored(handler, chat_id, user_id, action, detail, stored_now)
        return True

    # ``/count`` from the menu (or any tool that needs one more detail):
    # this message is that detail.
    if stage == PendingActionStore.STAGE_NEEDLE:
        needle = text.strip()
        if not needle:
            return False
        stored = _stored_file(handler, user_id)
        if stored is not None:
            # The file is already here: the argument was the last missing
            # piece, so the tool runs right away instead of asking again.
            PendingActionStore.pop(handler.platform_name, user_id)
            _run_stored(handler, chat_id, user_id, action, needle, stored)
            return True
        _arm(handler, chat_id, user_id, action, needle)
        if action == FileAction.COUNT:
            _ask(
                handler,
                chat_id,
                f"📎 حالا فایل یا متنی را بفرستید تا «{needle}» در آن شمرده شود:",
            )
        else:
            _ask(handler, chat_id, f"📎 «{needle}» ثبت شد — حالا فایل مورد نظر را بفرستید:")
        return True

    if action not in TEXT_ACTIONS:
        # A file is expected: answer instead of pretending nothing happened —
        # once per attempt, so chatting in between is not met with a loop.
        if PendingActionStore.notify_once(handler.platform_name, user_id):
            handler.send_message(
                chat_id,
                f"📎 در انتظار فایل برای «{_action_name(action)}» هستم — فایل را بفرستید "
                "یا دکمه‌ای دیگر از منو را بزنید.",
            )
        return True

    PendingActionStore.pop(handler.platform_name, user_id)
    _run_text(handler, chat_id, user_id, action, text, argument)
    return True


def handle_document(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    document: dict,
    caption: str = "",
    message_id: str = "",
) -> bool:
    """Run a file tool on an upload — or store the file for the tool to come.

    Both orders work: a tool chosen earlier runs on this upload, while an
    upload that arrives with no tool chosen is remembered and answered with
    the tool picker, so the next button or ``/command`` uses that very file.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        document: Media object from the platform update. Telegram reports a
            photo as a list of sizes — the caller passes the largest one.
        caption: Media caption. A menu label or a ``/command`` in the caption
            picks the tool for this very file — and, being the most recent
            instruction, it also outranks a tool armed by an earlier message.
        message_id: Id of the message carrying the upload, when known.

    Returns:
        ``True`` when the upload was consumed. ``False`` means the caption
        belongs to another handler (e.g. ``/ask ...``) and must be dispatched
        as text.
    """
    file_ref = str(document.get("file_id") or document.get("id") or "")
    declared_name = str(document.get("file_name") or "").strip()
    declared_mime = str(document.get("mime_type") or "").strip()
    # Bale/Telegram report the size up front: refuse huge files before downloading.
    declared = int(document.get("file_size") or 0)
    if not file_ref:
        return False
    if declared and declared > MAX_FILE_SIZE:
        handler.send_message(
            chat_id,
            f"❌ حجم فایل بیش از حد مجاز است "
            f"({human_size(declared)} > {human_size(MAX_FILE_SIZE)}).\n"
            "لطفاً فایل کوچک‌تری بفرستید یا آن را چند بخش کنید.",
        )
        return True

    # ``/merge`` keeps its pending action until the batch is finalised.
    merging = PendingActionStore.merge_count(handler.platform_name, user_id) > 0
    hinted = resolve_action(caption) if caption else None
    if hinted is not None:
        # The caption rides on THIS message, so it outranks a tool armed by an
        # earlier one: one upload can carry both the file and its tool.
        PendingActionStore.set(
            handler.platform_name,
            user_id,
            hinted[0],
            hinted[1],
            PendingActionStore.STAGE_READY,
            chat_id=chat_id,
            message_id=message_id,
        )
    elif caption and caption.lstrip().startswith("/"):
        # Not a tool ("/ask …"): the text handler owns this caption.
        return False

    progress = Progress(
        platform=handler.platform_name,
        chat_id=str(chat_id),
        title=f"پردازش {declared_name or 'file'}",
    )
    progress.start(filename=declared_name, size=declared)
    try:
        data, downloaded_name, downloaded_mime = _download(handler, file_ref, progress=progress)
    except FileToolError as exc:
        progress.fail(str(exc))
        return True
    # Stage 1 is over: close the bar at 100 % (live streams already did).
    progress.download_finished()

    # The platform's own name is authoritative: the download path often carries
    # no extension at all, and every tool dispatches on the name and mime type.
    name = declared_name or downloaded_name or "file"
    mime_type = declared_mime or downloaded_mime or "application/octet-stream"
    temp = _track_temp(handler, user_id, name, data, file_ref=file_ref)

    pending = (
        PendingActionStore.get(handler.platform_name, user_id)
        if merging
        else PendingActionStore.pop(handler.platform_name, user_id)
    )
    if pending is None or not pending.action:
        # No tool was chosen: keep the file for the next one and turn this
        # very status message into the receipt carrying the tool picker.
        _remember_file(
            handler,
            chat_id,
            user_id,
            data=data,
            name=name,
            mime_type=mime_type,
            file_ref=file_ref,
            message_id=message_id,
            replaced=pending.file_name if pending is not None else "",
            progress=progress,
        )
        return True

    if pending.action in NEEDS_ARGUMENT and not (pending.argument or "").strip():
        # The tool was chosen but its detail (a password, a size) is still
        # missing: park the upload and ask for that detail instead of running
        # blind — a run with no password only ever answers "send the password"
        # and threw the pending state away, which is what made the prompt loop.
        _remember_file(
            handler,
            chat_id,
            user_id,
            data=data,
            name=name,
            mime_type=mime_type,
            file_ref=file_ref,
            message_id=message_id,
            replaced=pending.file_name,
            progress=progress,
            action=pending.action,
            stage=PendingActionStore.STAGE_ARGUMENT,
            prompt=ARGUMENT_PROMPTS.get(pending.action, "✍️ مورد نیاز را بفرستید:"),
        )
        return True

    _process(
        handler,
        chat_id,
        user_id,
        action=pending.action,
        argument=pending.argument,
        file_ref=file_ref,
        name=name,
        mime_type=mime_type,
        data=data,
        progress=progress,
        temp=temp,
    )
    return True


def _remember_file(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    *,
    data: bytes,
    name: str,
    mime_type: str,
    file_ref: str,
    message_id: str,
    replaced: str,
    progress: Progress,
    action: str = "",
    stage: str = PendingActionStore.STAGE_FILE,
    prompt: str = "",
) -> None:
    """Store a file that arrived with no tool chosen and show its receipt.

    The row written here is what the ``filetool:`` buttons point at: it lives
    in the database, so the buttons keep working after a worker restart and on
    every other gunicorn worker.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        data: The downloaded bytes (size and digest of the receipt).
        name: File name to show.
        mime_type: Mime type of the file.
        file_ref: Platform file reference.
        message_id: Id of the message carrying the upload, when known.
        replaced: Name of a previous file this one replaces, if any.
        progress: Status message to turn into the receipt.
        action: Tool already chosen that is waiting for this file (empty for
            the plain "a file is waiting" receipt).
        stage: Stage to park the pending action at.
        prompt: When set, the receipt carries no picker — the message right
            after it is this prompt (the password/size the tool waits for).
    """
    from apps.bridge import keyboards as kb

    row = _record(
        handler,
        user_id,
        file_ref=file_ref,
        name=name,
        mime_type=mime_type,
        size=len(data),
        action="",
        result=None,
    )
    handle = str(row.pk) if row is not None else file_ref
    PendingActionStore.set(
        handler.platform_name,
        user_id,
        action,
        "",
        stage,
        file_id=file_ref,
        file_name=name,
        mime_type=mime_type,
        size=len(data),
        chat_id=chat_id,
        message_id=message_id,
        handle=handle,
    )
    receipt = _receipt_text(name, len(data), replaced)
    if prompt:
        # A tool is already armed: a picker here would contradict the prompt
        # that follows it, so the receipt stays a plain line.
        progress.finish(receipt)
        _ask(handler, chat_id, prompt)
        return
    progress.finish(receipt, markup=kb.file_tools_ikb(handle))


def _record(
    handler: CommandHandler,
    user_id: str,
    *,
    file_ref: str,
    name: str,
    mime_type: str,
    size: int,
    action: str,
    result: FileResult | None,
) -> UploadedFile | None:
    """Persist one operation, returning the row (or ``None`` if it failed).

    Writing the row is also what retires the receipt of a file that was just
    used: the row becomes the newest one and no longer an unused receipt, so
    the next command cannot silently reuse a file the user moved past.

    Args:
        handler: Command handler.
        user_id: User id.
        file_ref: Platform reference of the source file.
        name: Source file name.
        mime_type: Source mime type.
        size: Size in bytes.
        action: Action performed.
        result: The outcome.

    Returns:
        The saved row, or ``None`` when the write failed (never raises).
    """
    try:
        return save_result(
            user_id=user_id,
            platform=handler.platform_name,
            file_ref=file_ref,
            filename=name,
            mime_type=mime_type,
            size=size,
            action=action,
            result=result,
        )
    except Exception:  # pragma: no cover - a DB write must not lose a result
        logger.exception("Could not save UploadedFile row")
        return None


def _handle_for(platform: str, user_id: str, file_ref: str) -> str:
    """Short callback handle for a file: its ``UploadedFile`` id when known.

    Args:
        platform: Platform name.
        user_id: User id.
        file_ref: Platform file reference.

    Returns:
        The row id, or the raw reference when no row exists (a platform file
        id that is too long simply drops the buttons that need it).
    """
    if not file_ref:
        return ""
    try:
        row = (
            UploadedFile.objects.filter(
                platform=platform,
                user_id=str(user_id),
                file_ref=file_ref[:255],
            )
            .order_by("-created_at")
            .first()
        )
    except Exception:  # pragma: no cover - a lookup must never lose a result
        logger.debug("Handle lookup failed", exc_info=True)
        row = None
    return str(row.pk) if row is not None else file_ref


def _ask_format(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    *,
    data: bytes,
    name: str,
    mime_type: str,
    file_ref: str,
    progress: Progress,
) -> bool:
    """Turn the status line into the ``/convert`` format picker.

    The source type is read from the bytes (magic numbers), so a PDF that
    lost its extension still offers PDF targets. The upload is kept in two
    places until the user presses a target: on disk, so no second download is
    needed, and in a database-backed receipt row, because the press may land
    on a gunicorn worker that never saw this upload.

    Args:
        handler: Command handler.
        chat_id: Chat the picker is shown in.
        user_id: User the file belongs to.
        data: The downloaded bytes.
        name: Source file name.
        mime_type: Source mime type.
        file_ref: Platform reference of the source file.
        progress: Status message to turn into the picker.

    Returns:
        ``True`` when a picker was shown; ``False`` when the type is unknown
        (the caller then falls back to the plain conversion).
    """
    from .keyboards import (
        convert_data,
        convert_prompt_text,
        convert_targets_for,
        convert_targets_ikb,
    )
    from .services import detect_file_type, file_group, file_type_label

    kind = detect_file_type(data, name)
    group = file_group(kind)
    targets = convert_targets_for(group)
    if not targets:
        return False
    row = _record(
        handler,
        user_id,
        file_ref=file_ref,
        name=name,
        mime_type=mime_type,
        size=len(data),
        action="",
        result=None,
    )
    handle = (
        str(row.pk) if row is not None else _handle_for(handler.platform_name, user_id, file_ref)
    )
    if not handle or not any(convert_data(target, handle) for target in targets):
        # No short handle: every button would be dead on arrival. (A single
        # over-long target is simply dropped by ``convert_targets_ikb``.)
        return False
    PendingActionStore.set(
        handler.platform_name,
        user_id,
        str(FileAction.CONVERT),
        "",
        PendingActionStore.STAGE_FORMAT,
        file_id=file_ref,
        file_name=name,
        mime_type=mime_type,
        size=len(data),
        chat_id=chat_id,
        handle=handle,
    )
    progress.finish(convert_prompt_text(file_type_label(kind)), convert_targets_ikb(group, handle))
    return True


def _process(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    *,
    action: str,
    argument: str,
    file_ref: str,
    name: str,
    mime_type: str,
    data: bytes,
    progress: Progress,
    temp=None,
) -> bool:
    """Run one tool on an already downloaded file and deliver the result.

    Never raises: every failure is reported on the status message, so a broken
    tool can never take the webhook down with it.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        action: Action id to run.
        argument: Command argument.
        file_ref: Platform reference of the source file.
        name: Source file name.
        mime_type: Source mime type.
        data: The downloaded bytes.
        progress: Status message to walk through the four stages.
        temp: Temporary-file row to close (processed / error) once the run
            produced its result — ``None`` when cleanup is switched off.

    Returns:
        ``True`` when the run was handled (successfully or not).
    """
    # ``/convert`` must ask what the file should become *before* it runs:
    # silently picking TXT is exactly what users complained about. The parked
    # copy of the upload is deliberately left on disk until that answer comes.
    if action == FileAction.CONVERT and not (argument or "").strip():
        if _ask_format(
            handler,
            chat_id,
            user_id,
            data=data,
            name=name,
            mime_type=mime_type,
            file_ref=file_ref,
            progress=progress,
        ):
            return True

    progress.processing(_action_name(action))
    if action == FileAction.MERGE:
        try:
            progress.done("🧩 فایل برای ادغام ثبت شد")
            _handle_merge(handler, chat_id, user_id, name, data)
        finally:
            # The part lives in memory now: its bytes leave the disk at once.
            _finish_temp(temp)
        return True

    digest = file_digest(data)
    cached = cache_get(
        user_id=user_id,
        platform=handler.platform_name,
        file_hash=digest,
        command=action,
    )
    if cached is not None:
        progress.cached()
        # A replay is still an operation on this file: recording it is what
        # stops the receipt from serving the same upload to the next command.
        saved = _record(
            handler,
            user_id,
            file_ref=file_ref,
            name=name,
            mime_type=mime_type,
            size=len(data),
            action=action,
            result=cached.to_result(),
        )
        # The row id is the short handle the follow-up buttons carry.
        handle = (
            str(saved.pk)
            if saved is not None
            else _handle_for(handler.platform_name, user_id, file_ref)
        )
        try:
            _deliver(
                handler,
                chat_id,
                progress,
                action=action,
                handle=handle,
                result=cached.to_result(),
                name=name,
                note="⚡ از حافظه موقت خوانده شد",
            )
        finally:
            # Uploaded (or not): the source bytes are of no use any more.
            _finish_temp(temp)
        return True

    from apps.billing.services import QuotaError, QuotaService
    from apps.core import ratelimit

    # Per-user sliding window (flag RATE_LIMITING): a flooded tool user is told
    # exactly once per cooldown window and the run is skipped — their file is
    # cleaned up like any other failure.
    throttle_key = ratelimit.key_for(handler.platform_name, user_id)
    if not ratelimit.check("file", throttle_key).allowed:
        progress.finish(ratelimit.NOTICE)
        _finish_temp(temp, "rate_limited")
        return True

    try:
        check_size(data)
        # Plan quota: counted per actual execution (a cache hit above costs
        # nothing), after the size gate so rejected uploads keep their budget.
        QuotaService.consume(
            user_id=user_id,
            platform=handler.platform_name,
            scope="tool",
            action=action,
            detail={"file_name": str(name)[:100], "size_bytes": len(data)},
        )
        result = _run_tool(action, data, name, argument)
    except QuotaError as exc:
        progress.fail(str(exc))
        _finish_temp(temp, str(exc))
        return True
    except FileToolError as exc:
        progress.fail(str(exc))
        _finish_temp(temp, str(exc))
        return True
    except Exception as exc:  # pragma: no cover
        logger.exception("File action %s failed", action)
        progress.fail(f"خطا در پردازش فایل: {exc}")
        _finish_temp(temp, str(exc))
        return True

    _remember_result_path(
        temp,
        cache_store(
            user_id=user_id,
            platform=handler.platform_name,
            file_hash=digest,
            command=action,
            result=result,
        ),
    )

    saved = _record(
        handler,
        user_id,
        file_ref=file_ref,
        name=name,
        mime_type=mime_type,
        size=len(data),
        action=action,
        result=result,
    )
    # The row id is the short handle the follow-up buttons carry.
    handle = (
        str(saved.pk)
        if saved is not None
        else _handle_for(handler.platform_name, user_id, file_ref)
    )
    try:
        _deliver(handler, chat_id, progress, action=action, handle=handle, result=result, name=name)
    finally:
        # Uploaded (or not): the source bytes leave the disk right here, and
        # a crash in between is what the hourly cron sweep is there for.
        _finish_temp(temp)
    return True


def _deliver(
    handler: CommandHandler,
    chat_id: str,
    progress: Progress,
    *,
    action: str,
    handle: str,
    result: FileResult,
    name: str,
    note: str = "",
) -> bool:
    """Hand the result over and retire the status line.

    Two shapes, and the message has to end up clean in both of them:

    * **text** — the status message *becomes* the answer (edited in place), so
      the chat keeps one message with the follow-up buttons on it.
    * **file** — the status message is **deleted** and the file is sent as a
      new message, followed by the ``✅ انجام شد`` line carrying the buttons.
      A lingering status line would only orphan above the file.

    Args:
        handler: Command handler.
        chat_id: Chat id to answer in.
        progress: Status message to walk through its last stages.
        action: Action id that ran (enables ``🔁 دوباره``).
        handle: Row id of the stored file the buttons point back to.
        result: The tool result.
        name: Source file name.
        note: Optional extra line (used by the cache replay).

    Returns:
        ``True`` when something reached the user.
    """
    from apps.bridge import keyboards as kb

    after = kb.after_result_ikb(action, handle)
    # Deliver, then close the status line: "done" must never precede it.
    progress.uploading()

    payload = None
    if result.data:
        payload, delivered = result, "📄 فایل نتیجه ارسال شد"
        if not payload.filename:
            # A cached binary carries no name of its own.
            payload.filename = f"cached_{name}"
    elif len(result.text) > MAX_INLINE_TEXT:
        # A long extraction would be cut mid-sentence: send it as a .txt file.
        payload, delivered = _as_text_file(result, name), "📄 متن کامل به صورت فایل TXT ارسال شد"
    else:
        delivered = ""

    closing = note or delivered
    headline = progress.done_line()
    if payload is not None:
        removed = progress.delete()
        # A text extraction carries its own human report: ride it as the
        # closing line so the chat shows a readable Persian preview without
        # posting yet another separate message.
        report = (result.summary or "").strip()
        is_text_payload = (payload.mime_type or "") == "text/plain"
        _send_binary(handler, chat_id, payload, name)
        body = f"{headline}\n{closing}"
        if is_text_payload and report:
            body = f"{headline}\n{report}"
        if removed:
            handler.send_screen(chat_id, body, kb.HOME, markup=after)
        else:  # the status message survived: it becomes the closing line
            progress.finish(body, after)
        return True

    body = f"{headline}\n{closing}\n" if closing else f"{headline}\n"
    body += (
        f"{result.summary}\n\n{result.text}" if result.text else (result.summary or "✅ انجام شد.")
    )
    progress.finish(body, after)
    return True


def _as_text_file(result: FileResult, original_name: str) -> FileResult:
    """Wrap a long text result into a downloadable ``.txt`` payload.

    Args:
        result: The text result to deliver.
        original_name: Name of the source file (its stem is reused).

    Returns:
        A :class:`FileResult` carrying the text as bytes.
    """
    stem = (original_name or "result").rsplit(".", 1)[0].strip() or "result"
    return FileResult(
        text=result.text,
        data=result.text.encode("utf-8"),
        filename=f"{stem}.txt",
        mime_type="text/plain",
        summary=result.summary,
        stats=result.stats,
    )


def _send_binary(
    handler: CommandHandler,
    chat_id: str,
    result,
    original_name: str,
) -> None:
    """Upload a binary result back to the user.

    The summary rides along as the file's caption so no separate text line is
    needed: for a ``.txt`` the caller folds the same report into the closing
    line (see :func:`_deliver`), which keeps the status message in place and
    avoids an extra message in the chat.
    """
    from apps.platforms.base import PlatformFile
    from apps.platforms.registry import get_connector

    caption = (result.summary or "")[:1024]
    try:
        get_connector(handler.platform_name).upload_file(
            file=PlatformFile(
                content=result.data or b"",
                filename=result.filename or original_name,
                mime_type=result.mime_type or "application/octet-stream",
            ),
            target_chat_ref=str(chat_id),
            caption=caption,
        )
    except Exception:
        logger.exception("Could not upload result file")
        handler.send_message(chat_id, "⚠️ ارسال فایل خروجی ممکن نشد.")


def _handle_merge(
    handler: CommandHandler, chat_id: str, user_id: str, filename: str, data: bytes
) -> None:
    """Store one part of a ``/merge`` batch (the action stays pending)."""
    PendingActionStore.add_merge_part(handler.platform_name, user_id, (filename, data))
    # Keep the action pending so the next upload is collected too.
    PendingActionStore.set(handler.platform_name, user_id, FileAction.MERGE)
    total = PendingActionStore.merge_count(handler.platform_name, user_id)
    _ask(
        handler,
        chat_id,
        f"🧩 فایل «{filename}» ثبت شد ({total} فایل).\n" "برای پایان، دوباره /merge را بزنید.",
    )


def handle_merge_finalize(handler: CommandHandler, chat_id: str, user_id: str, _cmd: str) -> None:
    """``/merge`` — merge every stored part and send one PDF back."""
    from .tools import FileToolError, merge_uploaded

    files = PendingActionStore.pop_merge_parts(handler.platform_name, user_id)
    if not files:
        handler.send_message(chat_id, "📎 اول فایل‌های PDF را بفرستید و بعد /merge را بزنید.")
        return

    progress = Progress(
        platform=handler.platform_name,
        chat_id=str(chat_id),
        title=f"ادغام {len(files)} فایل",
    )
    progress.start(
        note="در حال آماده‌سازی فایل‌ها",
        filename=", ".join(name for name, _ in files),
        size=sum(len(data) for _, data in files),
        icon="🧩",
    )
    progress.processing(_action_name(str(FileAction.MERGE)))
    try:
        result = merge_uploaded(files)
    except FileToolError as exc:
        progress.fail(str(exc))
        return

    save_result(
        user_id=user_id,
        platform=handler.platform_name,
        file_ref="",
        filename=f"merge({len(files)})",
        mime_type="application/pdf",
        size=sum(len(data) for _, data in files),
        action=FileAction.MERGE,
        result=result,
    )
    _deliver(
        handler,
        chat_id,
        progress,
        action=str(FileAction.MERGE),
        handle="",
        result=result,
        name="merged.pdf",
        note="📄 فایل ادغام‌شده ارسال شد",
    )

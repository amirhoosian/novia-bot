"""File command handlers and the pending-action store.

Users pick a tool (``/extract`` …) and then send the file. The chosen action is
remembered in :class:`PendingAction` until the file arrives.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .cache import file_digest
from .cache import get as cache_get
from .cache import store as cache_store
from .models import FileAction
from .progress import STAGES, Progress
from .services import MAX_FILE_SIZE, check_size, human_size
from .tools import FileToolError, help_text, run_file_action, run_text_action, save_result

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler

logger = logging.getLogger(__name__)

#: How long a chosen action stays valid (seconds).
PENDING_TTL_SECONDS = 600

#: Actions that expect a file upload right after the command.
FILE_ACTIONS = {
    FileAction.EXTRACT,
    FileAction.CONVERT,
    FileAction.OCR,
    FileAction.MERGE,
    FileAction.SPLIT,
    FileAction.COMPRESS,
}


class PendingActionStore:
    """Tiny in-memory store of "user X chose action Y" (per process).

    Also keeps the uploaded parts of a ``/merge`` batch.
    """

    _store: dict[tuple[str, str], tuple[str, str]] = {}
    _merge: dict[tuple[str, str], list[tuple[str, bytes]]] = {}

    @classmethod
    def set(cls, platform: str, user_id: str, action: str, argument: str = "") -> None:
        """Remember the action a user just chose."""
        cls._store[(platform, str(user_id))] = (action, argument)

    @classmethod
    def pop(cls, platform: str, user_id: str) -> tuple[str, str] | None:
        """Return and forget the pending action."""
        return cls._store.pop((platform, str(user_id)), None)

    @classmethod
    def get(cls, platform: str, user_id: str) -> tuple[str, str] | None:
        """Return the pending action without forgetting it."""
        return cls._store.get((platform, str(user_id)))

    @classmethod
    def add_merge_part(cls, platform: str, user_id: str, part: tuple[str, bytes]) -> None:
        """Store one uploaded PDF for a pending ``/merge``."""
        cls._merge.setdefault((platform, str(user_id)), []).append(part)

    @classmethod
    def merge_count(cls, platform: str, user_id: str) -> int:
        """Number of files collected for a ``/merge``."""
        return len(cls._merge.get((platform, str(user_id)), []))

    @classmethod
    def pop_merge_parts(cls, platform: str, user_id: str) -> list[tuple[str, bytes]]:
        """Return and clear the collected ``/merge`` files."""
        return cls._merge.pop((platform, str(user_id)), [])


def _download(handler: CommandHandler, file_ref: str) -> tuple[bytes, str, str]:
    """Download an uploaded file through the platform connector.

    Args:
        handler: Command handler (provides the platform name).
        file_ref: Platform file reference.

    Returns:
        ``(bytes, filename, mime_type)``.

    Raises:
        FileToolError: If the download fails.
    """
    from apps.platforms.registry import get_connector

    try:
        platform_file = get_connector(handler.platform_name).download_file(file_ref)
    except Exception as exc:
        raise FileToolError(f"دریافت فایل ممکن نشد: {exc}") from exc
    return platform_file.content, platform_file.filename, platform_file.mime_type


def _prompt(handler: CommandHandler, chat_id: str, text: str) -> None:
    """Send a prompt carrying the file-tools glass keyboard.

    Falls back to a plain message when the keyboard cannot be delivered.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        text: Prompt text.
    """
    from apps.bridge import keyboards as kb

    handler.send_screen(chat_id, text, kb.FILES)


def handle_files_help(handler: CommandHandler, chat_id: str, _user_id: str, _cmd: str) -> None:
    """``/files`` — list every offline tool."""
    _prompt(handler, chat_id, help_text())


def handle_file_action(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """Handle one of the offline file/text commands.

    Text tools run immediately; file tools wait for the upload.
    """
    action, _, argument = cmd.strip().partition(" ")
    action = action.lstrip("/").strip().lower()
    argument = argument.strip()

    if (
        action
        in {
            FileAction.UPPER,
            FileAction.LOWER,
            FileAction.TRIM,
        }
        and not argument
    ):
        PendingActionStore.set(handler.platform_name, user_id, action)
        _prompt(handler, chat_id, "✍️ متن خود را بفرستید تا پردازش شود:")
        return

    if action in {
        FileAction.UPPER,
        FileAction.LOWER,
        FileAction.TRIM,
        FileAction.WORDCOUNT,
        FileAction.COUNT,
        FileAction.DEDUPE,
    }:
        if not argument:
            PendingActionStore.set(handler.platform_name, user_id, action)
            _prompt(handler, chat_id, "✍️ متن خود را بفرستید:")
            return
        # ``/count <needle> <text>`` — the first word is what we look for.
        if action == FileAction.COUNT:
            needle, _, rest = argument.partition(" ")
            if not rest:
                PendingActionStore.set(handler.platform_name, user_id, action, needle)
                _prompt(
                    handler,
                    chat_id,
                    f"✍️ متنی که می‌خواهید «{needle}» در آن شمرده شود را بفرستید:",
                )
                return
            _run_text(handler, chat_id, user_id, action, rest.strip(), needle)
            return
        _run_text(handler, chat_id, user_id, action, argument)
        return

    if action == FileAction.MERGE and PendingActionStore.merge_count(
        handler.platform_name, user_id
    ):
        handle_merge_finalize(handler, chat_id, user_id, cmd)
        return

    if action in FILE_ACTIONS:
        PendingActionStore.set(handler.platform_name, user_id, action, argument)
        hint = (
            "📎 چند فایل PDF را یکی‌یکی بفرستید و در پایان /merge را بزنید."
            if action == FileAction.MERGE
            else "📎 فایل مورد نظر را ارسال کنید."
        )
        _prompt(handler, chat_id, hint)
        return

    _prompt(handler, chat_id, help_text())


def _run_text(
    handler: CommandHandler,
    chat_id: str,
    user_id: str,
    action: str,
    text: str,
    argument: str = "",
) -> None:
    """Execute a text action and send the result (never raises)."""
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
    body = result.text if len(result.text) <= 3500 else result.text[:3500] + " …"
    handler.send_message(chat_id, f"{result.summary}\n\n{body}")


def handle_plain_text(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Run a pending text action when the user sends plain text.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        text: The message text.

    Returns:
        ``True`` when a pending action consumed the message.
    """
    pending = PendingActionStore.get(handler.platform_name, user_id)
    if pending is None or pending[0] not in {
        FileAction.UPPER,
        FileAction.LOWER,
        FileAction.TRIM,
        FileAction.WORDCOUNT,
        FileAction.COUNT,
        FileAction.DEDUPE,
    }:
        return False
    PendingActionStore.pop(handler.platform_name, user_id)
    _run_text(handler, chat_id, user_id, pending[0], text, pending[1])
    return True


def handle_document(handler: CommandHandler, chat_id: str, user_id: str, document: dict) -> bool:
    """Run a pending file action on an uploaded document.

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        document: The ``document`` object from the Bale update.

    Returns:
        ``True`` when a file was processed.
    """
    file_ref = str(document.get("file_id") or document.get("id") or "")
    filename = str(document.get("file_name") or "file")
    if not file_ref:
        return False
    # Bale reports the size up front: refuse huge files before downloading.
    declared = document.get("file_size") or 0
    if declared and int(declared) > MAX_FILE_SIZE:
        handler.send_message(
            chat_id,
            f"❌ حجم فایل بیش از حد مجاز است "
            f"({human_size(int(declared))} > {human_size(MAX_FILE_SIZE)}).\n"
            "لطفاً فایل کوچک‌تری بفرستید یا آن را چند بخش کنید.",
        )
        return True

    progress = Progress(
        platform=handler.platform_name,
        chat_id=str(chat_id),
        title=f"پردازش {filename}",
    )
    progress.start(STAGES["download"])
    try:
        data, real_name, mime_type = _download(handler, file_ref)
    except FileToolError as exc:
        progress.fail(str(exc))
        return True
    progress.update(STAGES["process"])

    # ``/merge`` keeps its pending action until the batch is finalised.
    merging = PendingActionStore.merge_count(handler.platform_name, user_id) > 0
    pending = (
        PendingActionStore.get(handler.platform_name, user_id)
        if merging
        else PendingActionStore.pop(handler.platform_name, user_id)
    )
    if pending is None:
        progress.done("فایل دریافت شد — یک دستور را انتخاب کنید")
        handler.send_message(
            chat_id,
            f"📥 فایل «{real_name or filename}» دریافت شد.\n"
            "حالا یکی از دستورها را بزنید، مثلا: /extract",
        )
        save_result(
            user_id=user_id,
            platform=handler.platform_name,
            file_ref=file_ref,
            filename=real_name or filename,
            mime_type=mime_type,
            size=len(data),
            action="",
            result=None,
        )
        return True

    action, argument = pending
    if action == FileAction.MERGE:
        progress.done("فایل برای ادغام ثبت شد")
        _handle_merge(handler, chat_id, user_id, real_name or filename, data)
        return True

    digest = file_digest(data)
    cached = cache_get(
        user_id=user_id,
        platform=handler.platform_name,
        file_hash=digest,
        command=action,
    )
    if cached is not None:
        progress.update(STAGES["cached"])
        _replay(
            handler,
            chat_id,
            cached,
            filename=real_name or filename,
        )
        progress.done("از حافظه موقت خوانده شد")
        return True

    progress.update(STAGES["process"])
    try:
        check_size(data)
        result = run_file_action(action, data, real_name or filename, argument)
    except FileToolError as exc:
        progress.fail(str(exc))
        return True
    except Exception as exc:  # pragma: no cover
        logger.exception("File action %s failed", action)
        progress.fail(f"خطا در پردازش فایل: {exc}")
        return True

    cache_store(
        user_id=user_id,
        platform=handler.platform_name,
        file_hash=digest,
        command=action,
        result=result,
    )
    progress.done(result.summary or "پردازش انجام شد")

    try:
        save_result(
            user_id=user_id,
            platform=handler.platform_name,
            file_ref=file_ref,
            filename=real_name or filename,
            mime_type=mime_type,
            size=len(data),
            action=action,
            result=result,
        )
    except Exception:  # pragma: no cover - DB write must not lose the result
        logger.exception("Could not save UploadedFile row")
    if result.data:
        _send_binary(handler, chat_id, result, real_name or filename)
    elif result.text:
        body = result.text if len(result.text) <= 3500 else result.text[:3500] + " …"
        handler.send_message(chat_id, f"{result.summary}\n\n{body}")
    else:
        handler.send_message(chat_id, result.summary or "✅ انجام شد.")
    return True


def _replay(handler, chat_id, cached, filename: str = "") -> None:
    """Send a cached result to the user.

    Args:
        handler: Command handler.
        chat_id: Target chat.
        cached: The :class:`apps.files.cache.CacheEntry` to replay.
        filename: Original file name (fallback name for cached binaries).
    """
    if cached.data:
        result = cached.to_result()
        if not result.filename:
            result.filename = f"cached_{filename}"
        _send_binary(handler, chat_id, result, filename)
        return
    body = cached.text or cached.summary
    if body:
        handler.send_message(chat_id, f"⚡ {cached.summary}\n\n{body[:3500]}")


def _send_binary(
    handler: CommandHandler,
    chat_id: str,
    result,
    original_name: str,
) -> None:
    """Upload a binary result back to the user."""
    from apps.platforms.base import PlatformFile
    from apps.platforms.registry import get_connector

    try:
        get_connector(handler.platform_name).upload_file(
            file=PlatformFile(
                content=result.data or b"",
                filename=result.filename or original_name,
                mime_type=result.mime_type or "application/octet-stream",
            ),
            target_chat_ref=str(chat_id),
            caption=(result.summary or "")[:1024],
        )
    except Exception:
        logger.exception("Could not upload result file")
        handler.send_message(chat_id, "⚠️ ارسال فایل خروجی ممکن نشد.")
        return
    handler.send_message(chat_id, result.summary or "✅ فایل آماده شد.")


def _handle_merge(
    handler: CommandHandler, chat_id: str, user_id: str, filename: str, data: bytes
) -> None:
    """Store one part of a ``/merge`` batch (the action stays pending)."""
    PendingActionStore.add_merge_part(handler.platform_name, user_id, (filename, data))
    # Keep the action pending so the next upload is collected too.
    PendingActionStore.set(handler.platform_name, user_id, FileAction.MERGE)
    total = PendingActionStore.merge_count(handler.platform_name, user_id)
    _prompt(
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
    try:
        result = merge_uploaded(files)
    except FileToolError as exc:
        handler.send_message(chat_id, f"❌ {exc}")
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
    _send_binary(handler, chat_id, result, "merged.pdf")

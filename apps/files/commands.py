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
}


class PendingActionStore:
    """Tiny in-memory store of "user X chose action Y" (per process).

    A pending action is ``(action, argument, stage)``. ``stage`` is ``"ready"``
    for every tool except ``/count`` started from a menu button, which waits in
    the ``"needle"`` stage for the phrase the user wants to count.

    Also keeps the uploaded parts of a ``/merge`` batch.
    """

    #: Stages of a pending action.
    STAGE_READY = "ready"
    STAGE_NEEDLE = "needle"

    _store: dict[tuple[str, str], tuple[str, str, str]] = {}
    _merge: dict[tuple[str, str], list[tuple[str, bytes]]] = {}
    #: Users who were already told that a tool is waiting for their file, so
    #: chatting in between does not repeat the same hint on every message.
    _notified: set[tuple[str, str]] = set()

    @classmethod
    def set(
        cls,
        platform: str,
        user_id: str,
        action: str,
        argument: str = "",
        stage: str = STAGE_READY,
    ) -> None:
        """Remember the action a user just chose."""
        cls._store[(platform, str(user_id))] = (action, argument, stage)
        cls._notified.discard((platform, str(user_id)))

    @classmethod
    def pop(cls, platform: str, user_id: str) -> tuple[str, str, str] | None:
        """Return and forget the pending action."""
        cls._notified.discard((platform, str(user_id)))
        return cls._store.pop((platform, str(user_id)), None)

    @classmethod
    def get(cls, platform: str, user_id: str) -> tuple[str, str, str] | None:
        """Return the pending action without forgetting it."""
        return cls._store.get((platform, str(user_id)))

    @classmethod
    def notify_once(cls, platform: str, user_id: str) -> bool:
        """Return ``True`` only the first time this user is asked for a file."""
        key = (platform, str(user_id))
        if key in cls._notified:
            return False
        cls._notified.add(key)
        return True

    @classmethod
    def clear_all(cls) -> None:
        """Forget every pending action, merge batch and pending hint."""
        cls._store.clear()
        cls._merge.clear()
        cls._notified.clear()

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


#: Menu button label → action id. Mirrors ``files_ikb()`` in
#: :mod:`apps.bridge.keyboards`; ``test_every_menu_label_matches_the_keyboard``
#: fails when a button is renamed on either side.
MENU_LABELS: dict[str, str] = {
    "📄 استخراج متن": str(FileAction.EXTRACT),
    "🔢 شمارش کلمات": str(FileAction.WORDCOUNT),
    "🔄 تبدیل": str(FileAction.CONVERT),
    "✂️ تقسیم": str(FileAction.SPLIT),
    "🧩 ادغام": str(FileAction.MERGE),
    "🗜 فشرده‌سازی": str(FileAction.COMPRESS),
    "🔍 تایپ نوری (OCR)": str(FileAction.OCR),
    "🔠 بزرگ": str(FileAction.UPPER),
    "🔡 کوچک": str(FileAction.LOWER),
    "✂️ حذف فاصله": str(FileAction.TRIM),
    "🧹 حذف تکراری": str(FileAction.DEDUPE),
    "🔢 شمارش عبارت": str(FileAction.COUNT),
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
            if action == FileAction.COUNT:
                # A menu button carries no needle: ask for it first, then the
                # text (or file) that will be searched.
                PendingActionStore.set(
                    handler.platform_name, user_id, action, "", PendingActionStore.STAGE_NEEDLE
                )
                _prompt(handler, chat_id, "✍️ چه عبارتی را می‌خواهید بشمارید؟")
                return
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
    body = (
        result.text if len(result.text) <= MAX_INLINE_TEXT else result.text[:MAX_INLINE_TEXT] + " …"
    )
    handler.send_message(chat_id, f"{result.summary}\n\n{body}")


def handle_plain_text(handler: CommandHandler, chat_id: str, user_id: str, text: str) -> bool:
    """Run a pending text action when the user sends plain text.

    Also keeps the conversation honest while a tool waits: the needle of a
    button-started ``/count`` is collected here, and a file that was asked for
    is requested again instead of leaving the message unanswered.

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
    action, argument, stage = pending

    # ``/count`` from the menu: this message is the phrase to look for.
    if stage == PendingActionStore.STAGE_NEEDLE:
        needle = text.strip()
        if not needle:
            return False
        PendingActionStore.set(handler.platform_name, user_id, action, needle)
        _prompt(
            handler,
            chat_id,
            f"📎 حالا فایل یا متنی را بفرستید تا «{needle}» در آن شمرده شود:",
        )
        return True

    if action not in {
        FileAction.UPPER,
        FileAction.LOWER,
        FileAction.TRIM,
        FileAction.WORDCOUNT,
        FileAction.COUNT,
        FileAction.DEDUPE,
    }:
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
) -> bool:
    """Run a pending file action on an uploaded document (or photo).

    Args:
        handler: Command handler.
        chat_id: Chat id.
        user_id: User id.
        document: Media object from the platform update. Telegram reports a
            photo as a list of sizes — the caller passes the largest one.
        caption: Media caption. A menu label or a ``/command`` in the caption
            picks the tool for this very file — and, being the most recent
            instruction, it also outranks a tool armed by an earlier message.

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
    pending = PendingActionStore.get(handler.platform_name, user_id)
    hinted = resolve_action(caption) if caption else None
    if hinted is not None:
        # The caption rides on THIS message, so it outranks a tool armed by an
        # earlier one: one upload can carry both the file and its tool.
        pending = (hinted[0], hinted[1], PendingActionStore.STAGE_READY)
        PendingActionStore.set(handler.platform_name, user_id, *pending)
    elif pending is None and caption and caption.lstrip().startswith("/"):
        # Not a tool ("/ask …"): the text handler owns this caption.
        return False

    progress = Progress(
        platform=handler.platform_name,
        chat_id=str(chat_id),
        title=f"پردازش {declared_name or 'file'}",
    )
    progress.start(filename=declared_name, size=declared)
    try:
        data, downloaded_name, downloaded_mime = _download(handler, file_ref)
    except FileToolError as exc:
        progress.fail(str(exc))
        return True

    # The platform's own name is authoritative: the download path often carries
    # no extension at all, and every tool dispatches on the name and mime type.
    name = declared_name or downloaded_name or "file"
    mime_type = declared_mime or downloaded_mime or "application/octet-stream"

    pending = (
        PendingActionStore.get(handler.platform_name, user_id)
        if merging
        else PendingActionStore.pop(handler.platform_name, user_id)
    )
    if pending is None:
        progress.close("📥 فایل دریافت شد — یک دستور را انتخاب کنید")
        handler.send_message(
            chat_id,
            f"📥 فایل «{name}» دریافت شد.\nحالا یکی از دستورها را بزنید، مثلا: /extract",
        )
        save_result(
            user_id=user_id,
            platform=handler.platform_name,
            file_ref=file_ref,
            filename=name,
            mime_type=mime_type,
            size=len(data),
            action="",
            result=None,
        )
        return True

    action, argument, _stage = pending
    progress.processing(_action_name(action))
    if action == FileAction.MERGE:
        progress.done("🧩 فایل برای ادغام ثبت شد")
        _handle_merge(handler, chat_id, user_id, name, data)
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
        _replay(
            handler,
            chat_id,
            cached,
            filename=name,
        )
        progress.done("⚡ از حافظه موقت خوانده شد")
        return True

    try:
        check_size(data)
        result = run_file_action(action, data, name, argument)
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

    try:
        save_result(
            user_id=user_id,
            platform=handler.platform_name,
            file_ref=file_ref,
            filename=name,
            mime_type=mime_type,
            size=len(data),
            action=action,
            result=result,
        )
    except Exception:  # pragma: no cover - DB write must not lose the result
        logger.exception("Could not save UploadedFile row")

    # Deliver first, then close the status line: "done" must never precede it.
    progress.uploading()
    if result.data:
        _send_binary(handler, chat_id, result, name)
        progress.done("📄 فایل نتیجه ارسال شد")
    elif len(result.text) > MAX_INLINE_TEXT:
        # A long extraction would be cut mid-sentence: send it as a .txt file.
        _send_binary(handler, chat_id, _as_text_file(result, name), name)
        progress.done("📄 متن کامل به صورت فایل TXT ارسال شد")
    elif result.text:
        handler.send_message(chat_id, f"{result.summary}\n\n{result.text}")
        progress.done(result.summary or "✅ انجام شد.")
    else:
        handler.send_message(chat_id, result.summary or "✅ انجام شد.")
        progress.done(result.summary or "✅ انجام شد.")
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
    if not body:
        return
    if len(body) > MAX_INLINE_TEXT:
        # Same rule as the first run: the full answer goes out as a file.
        _send_binary(handler, chat_id, _as_text_file(cached.to_result(), filename), filename)
        return
    handler.send_message(chat_id, f"⚡ {cached.summary}\n\n{body}")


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

    progress.uploading()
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
    progress.done("📄 فایل ادغام‌شده ارسال شد")

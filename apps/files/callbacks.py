"""Inline ("glass") button callbacks for the file tools.

Three shapes of ``callback_data``:

``filetool:<action>:<ref>``
    Run that tool on the file identified by ``ref``. The press must **not**
    ask for the upload again — the whole point of the file-first flow is that
    the bot already has it.

``filetool:tools:<ref>``
    Reopen the tool picker for the same file (``📚 ابزارهای دیگه``).

``convert:<target>:<ref>``
    The user picked the destination format for a ``/convert`` that is waiting
    for one (see :mod:`apps.files.keyboards`).

``<ref>`` is the ``UploadedFile`` row id whenever the receipt could be saved:
it is short enough for the 64-byte ``callback_data`` limit and, being a
database id, it survives a gunicorn worker restart.
"""

from __future__ import annotations

import logging

from apps.bridge import keyboards as kb
from apps.bridge.callbacks import register_callback
from apps.bridge.uistate import retire_message

from .models import FileAction

logger = logging.getLogger(__name__)

#: ``filetool:`` pseudo-action that reopens the tool picker.
PICKER_ACTION = "tools"

#: ``callback_data`` prefix of the ``/convert`` format picker
#: (``convert:<target>:<ref>``). Defined here rather than in
#: :mod:`apps.files.keyboards` only to keep the dispatch table in one module.
CONVERT_PREFIX = "convert:"

#: Destination formats ``convert_file`` accepts (image and audio targets are
#: only reachable from the right source group, see ``CONVERT_TARGETS_BY_GROUP``).
CONVERTIBLE_TARGETS = frozenset(
    {"txt", "pdf", "docx", "md", "csv", "xlsx", "pptx", "png", "jpg", "webp", "mp3", "ogg", "wav"}
)


def _ack(platform: str, callback_query_id: str) -> None:
    """Stop the button spinner; the toast itself is best-effort.

    Args:
        platform: Platform name.
        callback_query_id: Id used to acknowledge the press.
    """
    if not callback_query_id:
        return
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).answer_callback_query(callback_query_id, "در حال اجرا…")
    except Exception:  # pragma: no cover - a missing toast is not an error
        logger.debug("Could not answer callback query", exc_info=True)


def _show_picker(
    handler,
    platform: str,
    target: str,
    stored,
    ref: str,
    message_id: str,
) -> None:
    """Show the tool picker for a stored file (edit-in-place when possible).

    Args:
        handler: Command handler.
        platform: Platform name.
        target: Chat to answer in.
        stored: The stored file, or ``None`` when it has expired.
        ref: Handle the buttons carried.
        message_id: Message carrying the pressed button.
    """
    from apps.bridge.nav import show_screen

    from .commands import _receipt_text

    if stored is None:
        show_screen(platform=platform, chat_id=target, screen=kb.FILES, message_id=message_id)
        return
    show_screen(
        platform=platform,
        chat_id=target,
        screen=kb.FILES,
        text=_receipt_text(stored.filename or "file", stored.size),
        markup=kb.file_tools_ikb(stored.handle or ref, stored.mime_type, stored.filename),
        message_id=message_id,
    )


def _resolve(platform: str, user_id: str, ref: str):
    """Turn a ``filetool:`` handle into the file it points at.

    Accepts the short ``UploadedFile`` id (the usual case) as well as a raw
    platform file id, so the buttons keep working even when the receipt row
    could not be written.

    Args:
        platform: Platform name.
        user_id: User who pressed the button.
        ref: Handle carried by the button.

    Returns:
        The stored file, or ``None`` when it no longer exists.
    """
    from .commands import PendingActionStore, StoredFile
    from .models import UploadedFile

    if not ref:
        return None
    pending = PendingActionStore.get(platform, user_id)
    if pending is not None and pending.file_id and ref in {pending.handle, pending.file_id}:
        return StoredFile(
            file_ref=pending.file_id,
            filename=pending.file_name,
            mime_type=pending.mime_type,
            size=pending.size,
            handle=pending.handle,
        )
    if not ref.isdigit():
        return StoredFile(file_ref=ref)
    try:
        row = UploadedFile.objects.filter(
            pk=int(ref), platform=platform, user_id=str(user_id)
        ).first()
    except Exception:  # pragma: no cover - a lookup must never 500 the webhook
        logger.debug("Could not resolve %r", ref, exc_info=True)
        return None
    if row is None or not row.file_ref:
        return None
    return StoredFile(
        file_ref=row.file_ref,
        filename=row.filename,
        mime_type=row.mime_type,
        size=int(row.size or 0),
        handle=str(row.pk),
    )


def handle_filetool_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Run a tool on the file a pressed button refers to.

    Args:
        platform: Platform name.
        callback_data: ``filetool:<action>:<ref>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: User who pressed the button.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the button, edited in place.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["FILES"]:
        return
    from apps.bridge.commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        return
    target = chat_id or user_id
    try:
        _ack(platform, callback_query_id)
    except Exception:
        pass

    payload = callback_data[len(kb.FILETOOL_PREFIX) :]
    action, _, ref = payload.partition(":")
    from .commands import NEEDS_ARGUMENT

    stored = _resolve(platform, user_id, ref)

    if action == PICKER_ACTION or action not in FileAction.values:
        # The picker re-renders in place: its own keyboard is the new state.
        _show_picker(handler, platform, target, stored, ref, message_id)
        return

    # A tool was chosen: the buttons that offered it are history now, and a
    # second press must not bring them back over whatever comes next — the
    # whole parent menu goes (legacy: its buttons are stripped).
    retire_message(platform, target, message_id)

    if stored is None:
        from .commands import PendingActionStore, _ask, _file_hint

        # The stored file expired — but the *choice* did not: arm the tool so
        # the next upload runs it instead of asking all over again.
        PendingActionStore.set(
            platform,
            user_id,
            action,
            "",
            PendingActionStore.STAGE_READY,
            chat_id=target,
        )
        _ask(handler, target, _file_hint(action))
        return
    from .commands import ARGUMENT_PROMPTS, PendingActionStore, _arm, _ask, _run_stored

    if action in NEEDS_ARGUMENT:
        # The tool needs an argument (password, size, etc.) — arm it with the
        # stored file and ask for the detail instead of running blind.
        _arm(handler, target, user_id, action, "", PendingActionStore.STAGE_ARGUMENT, stored=stored)
        _ask(
            handler,
            target,
            ARGUMENT_PROMPTS.get(str(action), "✍️ مورد نیاز را بفرستید:"),
        )
        return

    _run_stored(handler, target, user_id, action, "", stored)


def handle_convert_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Run ``/convert`` with the target format the user pressed.

    The picker itself is retired first (its buttons are spent), then the file
    it pointed at is loaded from the parked copy — no second download — and
    the conversion runs with the pressed target.

    Args:
        platform: Platform name.
        callback_data: ``convert:<target>:<ref>``.
        callback_query_id: Id used to acknowledge the press.
        user_id: User who pressed the button.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the button, retired before the run.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["FILES"]:
        return
    from apps.bridge.commands import get_command_handler

    handler = get_command_handler(platform)
    if handler is None:  # pragma: no cover - platform always registered in v1
        return
    target = chat_id or user_id
    _ack(platform, callback_query_id)

    payload = callback_data[len(CONVERT_PREFIX) :]
    wanted, _, ref = payload.partition(":")
    retire_message(platform, target, message_id)
    stored = _resolve(platform, user_id, ref) if wanted in CONVERTIBLE_TARGETS else None

    from .commands import PendingActionStore, _ask, _file_hint

    if stored is None:
        # The file expired (or the press was nonsense): keep the *choice* so
        # the next upload converts instead of asking for a format all over.
        PendingActionStore.set(
            platform,
            user_id,
            str(FileAction.CONVERT),
            "",
            PendingActionStore.STAGE_READY,
            chat_id=target,
        )
        _ask(handler, target, _file_hint(str(FileAction.CONVERT)))
        return

    from .commands import _run_stored

    PendingActionStore.pop(platform, user_id)
    _run_stored(handler, target, user_id, str(FileAction.CONVERT), wanted, stored)


def register() -> None:
    """Register the file-tool callbacks (idempotent)."""
    register_callback(kb.FILETOOL_PREFIX, handle_filetool_callback)
    register_callback(CONVERT_PREFIX, handle_convert_callback)


register()


__all__ = [
    "CONVERTIBLE_TARGETS",
    "CONVERT_PREFIX",
    "PICKER_ACTION",
    "handle_convert_callback",
    "handle_filetool_callback",
    "register",
]

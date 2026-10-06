"""The single store of what each user is currently waiting for.

``PendingActionStore`` answers one question: *what does this user expect next?*
— a file, a format, a password, or nothing at all. Everything else in the file
pipeline (the pickers, the prompts, the run itself) reads that answer before it
decides who owns an incoming update.

Why this is a database table and not a cache
--------------------------------------------
Production is ``gunicorn --workers 3`` with ``gthread`` threads
(``scripts/deploy.sh`` + ``gunicorn.conf.py``) and **no shared cache**:
``ASYNC_TASKS`` (Celery/Redis) is a disabled feature, so Django falls back to
``LocMemCache``, which is private to each worker process. A store built on that
cache gave every worker its own copy of the user's intent — the worker that
accepted the PDF knew about it, the worker that accepted ``1234`` did not, and
the password leaked out to the generic tool picker. Keeping the row in the
database (which all workers already share) fixes that by construction instead
of by luck.

Concurrency
-----------
Two threads appending to the same ``/merge`` batch would otherwise lose a file
to a read-modify-write race, so writes go through a compare-and-swap on
:meth:`apps.files.models.PendingState.version`: the update only lands when the
row still carries the version that was read, and the caller retries otherwise.
That is a real guard on both SQLite and MySQL — unlike a read-then-write, which
neither protects.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import NamedTuple

from django.utils import timezone

from .models import PendingState

logger = logging.getLogger(__name__)

#: How long a chosen action stays valid without activity (seconds).
PENDING_TTL_SECONDS = 600

#: Prefix of the parked ``/merge`` parts inside ``media/uploads``. The hourly
#: ``cleanup_temp_files`` sweep deletes anything there that outlives its TTL, so
#: an abandoned batch never leaks onto the disk.
MERGE_FILE_PREFIX = "merge_"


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


def _merge_dir() -> Path:
    """Directory holding the parked ``/merge`` parts (created on demand)."""
    from .services import uploads_dir

    return uploads_dir()


def _forget_parts(parts: list) -> None:
    """Delete the parked bytes of merge parts, ignoring a missing file.

    Args:
        parts: The ``merge_parts`` entries of a row.
    """
    for part in parts:
        path = str((part or {}).get("path") or "")
        if not path:
            continue
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:  # pragma: no cover - the sweeper may have won
            logger.debug("Could not delete merge part %s", path, exc_info=True)


class PendingActionStore:
    """The user's pending intent, kept in the database.

    One row per ``(platform, user_id)`` holds both the active intent and the
    parts of an unfinished ``/merge`` batch, so neither can be lost when a
    different gunicorn worker picks the next update up.

    A row *is* pending while :attr:`PendingState.stage` is non-empty; clearing
    the stage (``pop``) ends the intent without touching the merge batch.
    """

    STAGE_READY = "ready"
    STAGE_NEEDLE = "needle"
    #: A file is stored and waits for the tool the user picks next.
    STAGE_FILE = "file"
    #: A file arrived for ``/convert`` and waits for the target format.
    STAGE_FORMAT = "format"
    #: The file is already here and the tool waits for its one extra detail
    #: (a password, a size, page numbers) — the *file* always comes first.
    STAGE_ARGUMENT = "argument"

    #: How often a compare-and-swap write is retried before giving up.
    _CAS_RETRIES = 5

    # --- row helpers ---------------------------------------------------

    @classmethod
    def _expiry(cls) -> object:
        return timezone.now() + timedelta(seconds=PENDING_TTL_SECONDS)

    @classmethod
    def _drop(cls, row: PendingState) -> None:
        """Delete a row and the bytes it was holding on to."""
        _forget_parts(list(row.merge_parts or []))
        PendingState.objects.filter(pk=row.pk).delete()

    @classmethod
    def _live(cls, platform: str, user_id: str) -> PendingState | None:
        """The fresh row of this user, reaping it when its deadline passed.

        Args:
            platform: Platform name.
            user_id: User id.

        Returns:
            The row, or ``None`` when there is none or it has expired.
        """
        row = PendingState.objects.filter(platform=platform, user_id=str(user_id)).first()
        if row is None:
            return None
        if row.is_expired:
            cls._drop(row)
            return None
        return row

    @classmethod
    def _ensure(cls, platform: str, user_id: str) -> PendingState:
        """The row of this user, created when it does not exist yet."""
        row = cls._live(platform, user_id)
        if row is not None:
            return row
        try:
            return PendingState.objects.create(
                platform=platform,
                user_id=str(user_id),
                expires_at=cls._expiry(),
            )
        except Exception:  # pragma: no cover - another worker won the insert
            existing = PendingState.objects.filter(platform=platform, user_id=str(user_id)).first()
            if existing is None:
                raise
            return existing

    @classmethod
    def _cas(cls, row: PendingState, **fields) -> bool:
        """Apply ``fields`` only while the row still carries the read version.

        Args:
            row: The row as it was read.
            fields: Columns to write.

        Returns:
            ``True`` when the write landed, ``False`` when another writer
            changed the row first (the caller then re-reads and retries).
        """
        expected = int(row.version)
        fields["version"] = expected + 1
        fields["updated_at"] = timezone.now()
        updated = PendingState.objects.filter(pk=row.pk, version=expected).update(**fields)
        if not updated:
            return False
        row.refresh_from_db()
        return True

    # --- the pending intent --------------------------------------------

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
        """Remember the action a user just chose (and any file already sent).

        The ``/merge`` batch survives this call: it is a separate concern of
        the same row, and ``/merge`` re-arms the action after every part.
        """
        values = {
            "action": str(action),
            "argument": argument,
            "stage": stage,
            "file_id": file_id,
            "file_name": file_name,
            "mime_type": mime_type,
            "size": int(size or 0),
            "chat_id": chat_id,
            "message_id": message_id,
            "handle": handle,
            "notified": False,
            "expires_at": cls._expiry(),
        }
        for _ in range(cls._CAS_RETRIES):
            row = cls._ensure(platform, user_id)
            if cls._cas(row, **values):
                return
        logger.warning("Could not arm the pending action for %s:%s", platform, user_id)

    @classmethod
    def get(cls, platform: str, user_id: str) -> PendingAction | None:
        """Return the pending action without forgetting it."""
        row = cls._live(platform, user_id)
        if row is None or not row.stage:
            return None
        return cls._as_action(row)

    @classmethod
    def pop(cls, platform: str, user_id: str) -> PendingAction | None:
        """Return and forget the pending action.

        Only the intent is cleared — the parked ``/merge`` parts belong to the
        same row and stay put, exactly as they did when they were a separate
        cache key.
        """
        for _ in range(cls._CAS_RETRIES):
            row = cls._live(platform, user_id)
            if row is None or not row.stage:
                return None
            action = cls._as_action(row)
            if cls._cas(
                row,
                action="",
                argument="",
                stage="",
                file_id="",
                file_name="",
                mime_type="",
                size=0,
                message_id="",
                handle="",
                notified=False,
                expires_at=cls._expiry(),
            ):
                return action
        return None

    @classmethod
    def _as_action(cls, row: PendingState) -> PendingAction:
        return PendingAction(
            action=row.action,
            argument=row.argument,
            stage=row.stage,
            file_id=row.file_id,
            file_name=row.file_name,
            mime_type=row.mime_type,
            size=int(row.size or 0),
            platform=row.platform,
            chat_id=row.chat_id,
            message_id=row.message_id,
            handle=row.handle,
        )

    @classmethod
    def reap_expired(cls, before=None) -> int:
        """Delete every workflow row whose deadline passed, with its bytes.

        A row is reaped on read too; this sweep is for the user who armed a
        tool and never came back, whose row would otherwise outlive the bot.

        Args:
            before: Only rows that expired before this instant. Defaults to now.

        Returns:
            The number of rows removed.
        """
        limit = before if before is not None else timezone.now()
        rows = list(PendingState.objects.filter(expires_at__lt=limit))
        if not rows:
            return 0
        for row in rows:
            _forget_parts(list(row.merge_parts or []))
        PendingState.objects.filter(pk__in=[row.pk for row in rows]).delete()
        return len(rows)

    @classmethod
    def notify_once(cls, platform: str, user_id: str) -> bool:
        """Return ``True`` only the first time this user is asked for a file."""
        for _ in range(cls._CAS_RETRIES):
            row = cls._ensure(platform, user_id)
            if row.notified:
                return False
            if cls._cas(row, notified=True, expires_at=cls._expiry()):
                return True
        return False

    @classmethod
    def clear(cls, platform: str, user_id: str) -> None:
        """Clear the pending action — and the batch — of a specific user."""
        row = PendingState.objects.filter(platform=platform, user_id=str(user_id)).first()
        if row is not None:
            cls._drop(row)

    @classmethod
    def clear_all(cls) -> None:
        """Forget every pending action, merge batch and pending hint.

        Used between tests and by the admin "purge history" control. The parked
        merge parts go with the rows so nothing is left on disk.
        """
        for row in PendingState.objects.all():
            _forget_parts(list(row.merge_parts or []))
        PendingState.objects.all().delete()

    # --- /merge batch ---------------------------------------------------

    @classmethod
    def add_merge_part(cls, platform: str, user_id: str, part: tuple[str, bytes]) -> None:
        """Park one uploaded PDF for a pending ``/merge``.

        The bytes go to ``media/uploads`` — the DB row only carries the path —
        so a batch survives a worker switch and never bloats a row.

        Args:
            platform: Platform name.
            user_id: User id.
            part: ``(filename, data)`` to append.
        """
        name, data = part
        stem = "".join(c if c.isalnum() or c in "._-" else "_" for c in (name or "file"))
        path = _merge_dir() / f"{MERGE_FILE_PREFIX}{uuid.uuid4().hex[:12]}_{stem[:100] or 'part'}"
        try:
            path.write_bytes(data)
        except OSError:  # pragma: no cover - disk full / read-only volume
            logger.exception("Could not park a merge part")
            return

        entry = {"name": name, "path": str(path)}
        for _ in range(cls._CAS_RETRIES):
            row = cls._ensure(platform, user_id)
            parts = list(row.merge_parts or [])
            parts.append(entry)
            if cls._cas(row, merge_parts=parts, expires_at=cls._expiry()):
                return
        _forget_parts([entry])
        logger.warning("Could not record a merge part for %s:%s", platform, user_id)

    @classmethod
    def merge_count(cls, platform: str, user_id: str) -> int:
        """Number of files collected for a pending ``/merge``."""
        row = cls._live(platform, user_id)
        if row is None:
            return 0
        return len(row.merge_parts or [])

    @classmethod
    def pop_merge_parts(cls, platform: str, user_id: str) -> list[tuple[str, bytes]]:
        """Return and clear the collected ``/merge`` files.

        Returns:
            ``[(filename, data), …]`` in the order they arrived. A part whose
            bytes went missing is skipped rather than failing the batch.
        """
        row = cls._live(platform, user_id)
        if row is None:
            return []
        parts = list(row.merge_parts or [])
        if not parts:
            return []
        files: list[tuple[str, bytes]] = []
        for part in parts:
            path = str((part or {}).get("path") or "")
            try:
                files.append((str((part or {}).get("name") or "file"), Path(path).read_bytes()))
            except OSError:
                logger.warning("Merge part %s is gone; skipping it", path)
        for _ in range(cls._CAS_RETRIES):
            current = cls._live(platform, user_id)
            if current is None or cls._cas(current, merge_parts=[], expires_at=cls._expiry()):
                break
        _forget_parts(parts)
        return files


__all__ = [
    "MERGE_FILE_PREFIX",
    "PENDING_TTL_SECONDS",
    "PendingAction",
    "PendingActionStore",
]

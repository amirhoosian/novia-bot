"""Short-lived cache for file-tool results.

The same file is often processed several times (``/extract`` then
``/convert``, or an accidental re-send). Re-running a 3–15 second job for a
byte-identical file is pure waste, so results are cached for an hour, keyed by
``(user, sha256(file), command)``.

Design notes:

* the key includes the command, so different actions never collide;
* binary results live on disk, text results are stored in the DB (small);
* a cache miss is never an error — the caller simply processes the file;
* the TTL keeps disk usage bounded; :func:`purge_expired` cleans up.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import ProcessedFile
from .services import FileResult

logger = logging.getLogger(__name__)

#: How long a cached result stays valid.
DEFAULT_TTL = timedelta(hours=1)

#: Sub-directory (under MEDIA_ROOT) holding binary results.
CACHE_DIR = "file_cache"


@dataclass(frozen=True)
class CacheEntry:
    """A cached result, ready to be replayed to the user.

    Attributes:
        summary: The Persian summary produced last time.
        text: Cached text result (empty for binary results).
        source_name: Original name of the processed file.
        data: Cached binary result (``None`` for text results).
        filename: Suggested file name for ``data``.
        mime_type: Mime type of ``data``.
    """

    summary: str
    text: str = ""
    data: bytes | None = None
    filename: str = ""
    mime_type: str = ""
    source_name: str = ""

    def to_result(self) -> FileResult:
        """Rebuild a :class:`FileResult` so the entry can be replayed.

        Returns:
            A :class:`FileResult` carrying the cached payload.
        """
        return FileResult(
            text=self.text,
            data=self.data,
            filename=self.filename,
            mime_type=self.mime_type,
            summary=self.summary,
        )


def file_digest(data: bytes) -> str:
    """Return the SHA-256 hex digest of a file.

    Args:
        data: Raw file bytes.

    Returns:
        A 64-character hex digest.
    """
    return hashlib.sha256(data).hexdigest()


def _cache_root() -> object:
    """Return the directory holding cached binary results.

    Returns:
        A ``pathlib.Path`` under ``MEDIA_ROOT``.
    """
    from pathlib import Path

    return Path(settings.MEDIA_ROOT) / CACHE_DIR


def _result_to_result(entry: ProcessedFile) -> CacheEntry | None:
    """Rebuild a :class:`CacheEntry` from a database row.

    Args:
        entry: The cached row.

    Returns:
        The entry, or ``None`` when the stored file has disappeared.
    """
    data: bytes | None = None
    if entry.result_path:
        from pathlib import Path

        path = Path(entry.result_path)
        if not path.exists():
            return None
        data = path.read_bytes()
    return CacheEntry(
        summary=entry.result_summary,
        text=entry.result_text,
        data=data,
        filename=entry.result_filename
        or (Path(entry.result_path).name if entry.result_path else ""),
    )


def get(
    *,
    user_id: str,
    platform: str,
    file_hash: str,
    command: str,
    ttl: timedelta = DEFAULT_TTL,
) -> CacheEntry | None:
    """Return a cached result, or ``None`` on a miss.

    Args:
        user_id: Owner id.
        platform: Platform name.
        file_hash: Digest of the source file.
        command: The action that produced the result.
        ttl: How long the entry stays valid.

    Returns:
        The cached :class:`CacheEntry`, or ``None``.
    """
    cutoff = timezone.now() - ttl
    row = (
        ProcessedFile.objects.filter(
            user_id=str(user_id),
            platform=platform,
            file_hash=file_hash,
            command=command,
            created_at__gte=cutoff,
        )
        .order_by("-created_at")
        .first()
    )
    if row is None:
        return None
    entry = _result_to_result(row)
    if entry is None:
        # The file on disk was removed: treat it as a miss and drop the row.
        row.delete()
        return None
    logger.info("Cache hit for %s/%s", command, file_hash[:12])
    return entry


def store(
    *,
    user_id: str,
    platform: str,
    file_hash: str,
    command: str,
    result: FileResult,
) -> str:
    """Cache a result for later reuse.

    Failures are logged but never raised — caching is an optimisation.

    Args:
        user_id: Owner id.
        platform: Platform name.
        file_hash: Digest of the source file.
        command: The action that produced the result.
        result: The result to cache.

    Returns:
        Path of the file written for a binary result (``""`` for text results,
        which live in the database) — the caller records it on the temp row so
        the safety-net sweep can bound the disk usage.
    """
    result_path = ""
    try:
        result_path = ""
        result_filename = ""
        text_payload = ""
        if result.data:
            root = _cache_root()
            root.mkdir(parents=True, exist_ok=True)
            stem = result.filename or "result"
            target = root / f"{file_hash[:16]}_{command}_{stem}"
            target.write_bytes(result.data)
            result_path = str(target)
            result_filename = result.filename
        elif result.text:
            text_payload = result.text[:20000]

        ProcessedFile.objects.create(
            user_id=str(user_id),
            platform=platform,
            file_hash=file_hash,
            command=command,
            result_path=result_path,
            result_filename=result_filename[:255],
            result_summary=(result.summary or "")[:2000],
            result_text=text_payload,
        )
    except Exception:  # pragma: no cover - caching must never break a request
        logger.exception("Could not cache result for %s", command)
        return ""
    return result_path


def purge_expired(ttl: timedelta = DEFAULT_TTL) -> int:
    """Delete cache rows (and their files) older than the TTL.

    Args:
        ttl: Age threshold.

    Returns:
        Number of rows removed.
    """
    cutoff = timezone.now() - ttl
    rows = list(ProcessedFile.objects.filter(created_at__lt=cutoff))
    for row in rows:
        if row.result_path:
            from pathlib import Path

            try:
                Path(row.result_path).unlink(missing_ok=True)
            except OSError:  # pragma: no cover - best effort
                logger.debug("Could not delete %s", row.result_path)
    deleted, _ = ProcessedFile.objects.filter(pk__in=[r.pk for r in rows]).delete()
    return deleted

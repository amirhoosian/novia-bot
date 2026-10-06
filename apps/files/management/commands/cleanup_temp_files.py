"""Delete parked uploads older than three hours — rows **and** bytes.

Run from cron every hour::

    0 * * * * cd /home/amir/novia-bot && uv run python manage.py cleanup_temp_files >> /var/log/novia-cleanup.log 2>&1

The upload itself is deleted the moment its result is uploaded (see
``_finish_temp``), so this command is the **safety net**: it removes what a
crash in between left behind, plus the files nothing else ever cleaned:

1. every :class:`apps.files.models.TempFile` row older than the TTL loses its
   input copy and any ``result_path`` output it recorded, and then its row —
   success and failure are treated the same;
2. every stray file directly under ``media/uploads/`` older than the TTL is
   removed too, so an orphan left by a crash is cleaned up as well;
3. the result cache (``media/file_cache``, 1-hour TTL) is purged, so repeated
   runs stay fast without keeping bytes around forever.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.files.models import TEMP_TTL_HOURS, PendingState, TempFile
from apps.files.services import uploads_dir


def _media_root() -> Path:
    """The media root — the widest directory the sweep may touch.

    Returns:
        ``Path(MEDIA_ROOT)``.
    """
    return Path(settings.MEDIA_ROOT)


def _inside(path: Path, folder: Path) -> bool:
    """Whether ``path`` lives inside ``folder`` (both resolved).

    The cleanup never deletes anything it did not put there itself.

    Args:
        path: Candidate file.
        folder: The only directory it may be allowed to touch.

    Returns:
        ``True`` when the file is inside ``folder``.
    """
    try:
        path.resolve().relative_to(folder.resolve())
    except (OSError, ValueError):
        return False
    return True


def unlink_inside(path: str, folder: Path) -> bool:
    """Remove one file the bot wrote, provided it sits inside ``folder``.

    The cleanup never deletes anything it did not put there itself.

    Args:
        path: Path recorded on the row (input or output).
        folder: The only directory it may be allowed to touch.

    Returns:
        ``True`` when a file was deleted.
    """
    if not path:
        return False
    target = Path(path)
    if not _inside(target, folder):
        return False
    try:
        target.unlink()
        return True
    except OSError:
        return False


def sweep_uploads(folder: Path, cutoff) -> int:
    """Delete stray files under ``folder`` that are older than ``cutoff``.

    Args:
        folder: The uploads directory.
        cutoff: ``datetime`` threshold.

    Returns:
        Number of files deleted.
    """
    removed = 0
    try:
        entries = list(folder.iterdir())
    except OSError:  # pragma: no cover - the directory is created on demand
        return 0
    for entry in entries:
        if not entry.is_file():
            continue
        try:
            if entry.stat().st_mtime >= cutoff.timestamp():
                continue
            entry.unlink()
            removed += 1
        except OSError:  # pragma: no cover - race with another worker
            continue
    return removed


class Command(BaseCommand):
    """The ``cleanup_temp_files`` command."""

    help = "Delete temporary uploads older than 3 hours (rows and files)."

    def add_arguments(self, parser) -> None:
        """Add ``--hours`` so the TTL can be overridden in tests or by hand.

        Args:
            parser: The argument parser Django built for this command.
        """
        parser.add_argument(
            "--hours",
            type=float,
            default=float(TEMP_TTL_HOURS),
            help=f"Age in hours after which a file is deleted (default {TEMP_TTL_HOURS}).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be deleted without touching anything.",
        )

    def handle(self, *args, **options) -> None:
        """Run both sweeps and print a one-line summary.

        Args:
            *args: Positional arguments (unused).
            **options: Parsed options (``hours``, ``dry_run``).
        """
        from config.feature_flags import FEATURE_FLAGS

        if not FEATURE_FLAGS["FILE_CLEANUP"]:
            self.stdout.write("FILE_CLEANUP is off — nothing deleted.")
            return

        hours = float(options["hours"])
        dry_run = bool(options["dry_run"])
        cutoff = timezone.now() - timedelta(hours=hours)
        folder = uploads_dir()
        media_root = _media_root()

        rows = TempFile.objects.filter(created_at__lt=cutoff)
        row_count = rows.count()
        # A workflow row is reaped on read when its owner comes back; this is
        # the owner for the one whose owner never returned.
        workflow_count = PendingState.objects.filter(expires_at__lt=timezone.now()).count()
        files_deleted = 0
        cache_rows = 0
        if dry_run:
            files_deleted = sum(
                1 for row in rows if Path(row.path).is_file() and _inside(Path(row.path), folder)
            )
            files_deleted += sum(
                1
                for row in rows
                if row.result_path
                and Path(row.result_path).is_file()
                and _inside(Path(row.result_path), media_root)
            )
        else:
            for row in rows:
                files_deleted += 1 if unlink_inside(row.path, folder) else 0
                # A tool that wrote its result to disk recorded it here.
                files_deleted += 1 if unlink_inside(row.result_path, media_root) else 0
                row.delete()
            files_deleted += sweep_uploads(folder, cutoff)
            # The result cache (1-hour TTL) is swept in the same pass: without
            # it, ``media/file_cache`` grew for as long as the rows lived.
            from apps.files.cache import purge_expired

            cache_rows = purge_expired()
            # Dead workflow rows are removed with whatever they still park.
            from apps.files.state import PendingActionStore

            PendingActionStore.reap_expired()

        verb = "would delete" if dry_run else "deleted"
        self.stdout.write(
            f"cleanup_temp_files: {verb} {row_count} row(s), {files_deleted} file(s) "
            f"older than {hours:g}h, {cache_rows} cache row(s), "
            f"{workflow_count} workflow row(s)"
        )

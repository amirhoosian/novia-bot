"""Delete parked uploads older than three hours — rows **and** bytes.

Run from cron every hour::

    0 * * * * cd /home/amir/novia-bot && uv run python manage.py cleanup_temp_files >> /var/log/novia-cleanup.log 2>&1

Two sweeps happen in one pass:

1. every :class:`apps.files.models.TempFile` row older than the TTL loses its
   file (when that file sits where we put it) and its row — success and
   failure are treated the same, a temp file never outlives three hours;
2. every stray file directly under ``media/uploads/`` older than the TTL is
   removed too, so an orphan left by a crash is cleaned up as well.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.files.models import TEMP_TTL_HOURS, TempFile
from apps.files.services import uploads_dir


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


def unlink_parked(path: str, folder: Path) -> bool:
    """Remove one parked file, provided it sits inside ``folder``.

    Args:
        path: Path recorded on the row.
        folder: The uploads directory.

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

        rows = TempFile.objects.filter(created_at__lt=cutoff)
        row_count = rows.count()
        files_deleted = 0
        if dry_run:
            files_deleted = sum(
                1 for row in rows if Path(row.path).is_file() and _inside(Path(row.path), folder)
            )
        else:
            for row in rows:
                files_deleted += 1 if unlink_parked(row.path, folder) else 0
                row.delete()
            files_deleted += sweep_uploads(folder, cutoff)

        verb = "would delete" if dry_run else "deleted"
        self.stdout.write(
            f"cleanup_temp_files: {verb} {row_count} row(s), {files_deleted} file(s) "
            f"older than {hours:g}h"
        )

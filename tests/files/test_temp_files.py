"""The three-hour life of a parked upload (TASK 3).

A processed file must not outlive its usefulness: every download is parked on
disk together with a :class:`~apps.files.models.TempFile` row, the row is
closed the moment the run produced a result (or failed), and the
``cleanup_temp_files`` command — run hourly from cron — removes both the rows
and the bytes once they are older than three hours.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.files import commands
from apps.files.commands import handle_document
from apps.files.models import TEMP_TTL_HOURS, TempFile
from apps.files.services import uploads_dir
from apps.files.tools import FileToolError

from .helpers import make_handler

pytestmark = pytest.mark.django_db


def _run_extract(
    file_id: str,
    name: str,
    *,
    data: bytes = b"hello world",
    break_the_tool: bool = False,
) -> None:
    """Arm ``/extract`` and answer it with one download.

    Args:
        file_id: Platform reference of the upload.
        name: Original file name.
        data: Bytes the download produces (kept distinct per run so the
            result cache cannot serve the second run).
        break_the_tool: Make the tool itself fail, to exercise the error path.
    """
    handler, _sent = make_handler()
    handler.handle_command("1", "2", "/extract")
    tool = (
        patch("apps.files.commands.run_file_action", side_effect=FileToolError("خطای تست"))
        if break_the_tool
        else nullcontext()
    )
    with (
        patch(
            "apps.files.commands._download",
            return_value=(data, name, "text/plain"),
        ),
        tool,
    ):
        handle_document(handler, "1", "2", {"file_id": file_id, "file_name": name})


def test_every_download_is_parked_on_disk(stub_connector) -> None:
    """The run parks its bytes in ``media/uploads`` — and takes them away again."""
    _run_extract("f1", "a.txt")

    row = TempFile.objects.get()
    parked = Path(row.path)
    assert row.user_id == "2" and row.platform == "bale"
    assert row.file_ref == "f1", "the row does not remember which file it parked"
    assert parked.parent == uploads_dir(), "the file was parked outside media/uploads"
    # Parked during the run, deleted the moment the result was uploaded.
    assert row.deleted_at is not None, "the run did not close its parked file"
    assert not parked.exists(), "the parked copy outlived the upload"
    assert row.processed is True
    assert TEMP_TTL_HOURS == 3, "the cleanup TTL must stay at three hours"


def test_a_file_with_no_tool_stays_parked_for_reuse(stub_connector) -> None:
    """A receipt with no tool chosen keeps its copy — no second download later."""
    handler, _sent = make_handler()
    with patch(
        "apps.files.commands._download",
        return_value=(b"keep me", "a.txt", "text/plain"),
    ):
        handle_document(handler, "1", "2", {"file_id": "fx", "file_name": "a.txt"})

    row = TempFile.objects.get()
    assert row.deleted_at is None, "the file must wait for the tool that uses it"
    assert Path(row.path).read_bytes() == b"keep me"


def test_a_run_closes_its_parked_file(stub_connector) -> None:
    """Success marks ``processed``; a failing tool records the error text.

    Both copies leave the disk right away — a failed run is as disposable as
    a successful one, and the hourly cron is only the safety net.
    """
    _run_extract("f1", "a.txt")
    ok = TempFile.objects.get(path__contains="a.txt")
    assert ok.processed is True and ok.error == ""

    _run_extract("f2", "b.txt", data=b"broken bytes", break_the_tool=True)
    bad = TempFile.objects.exclude(pk=ok.pk).get()
    assert bad.processed is False
    assert "خطای تست" in bad.error, "the failure was not recorded on the row"
    assert ok.deleted_at is not None and bad.deleted_at is not None
    assert not Path(ok.path).exists(), "the successful run left its copy behind"
    assert not Path(bad.path).exists(), "the failed run left its copy behind"


def test_files_deleted_after_upload(stub_connector) -> None:
    """No input file outlives the run that uploaded its result.

    Two runs — one that succeeds and one whose tool fails — must both leave
    ``media/uploads`` completely empty: the cron sweep has nothing left to do
    for them. (The result cache under ``media/file_cache`` is the one
    deliberate exception: it is what makes a repeated request instant, and it
    is bounded by its one-hour TTL and the hourly purge.)
    """
    _run_extract("f1", "a.txt")
    _run_extract("f2", "b.txt", data=b"broken bytes", break_the_tool=True)

    leftovers = sorted(path.name for path in uploads_dir().glob("*"))
    assert leftovers == [], f"the runs left files behind: {leftovers}"
    rows = list(TempFile.objects.all())
    assert len(rows) == 2
    assert all(row.deleted_at is not None for row in rows)


def test_temp_files_cleaned_immediately(stub_connector) -> None:
    """Deletion happens inside the request — not three hours later in cron.

    The parked copy must exist *while* its result is being handed to the
    platform (so the run never depends on a file it already threw away) and be
    gone the instant ``handle_document`` returns.
    """
    delivered: list[bool] = []
    original_deliver = commands._deliver

    def spy(*args, **kwargs):
        row = TempFile.objects.first()
        delivered.append(bool(row and Path(row.path).is_file()))
        return original_deliver(*args, **kwargs)

    with patch("apps.files.commands._deliver", side_effect=spy):
        _run_extract("f1", "a.txt")

    assert delivered, "the run never delivered a result"
    assert all(delivered), "the file vanished before its result was uploaded"

    row = TempFile.objects.get()
    assert row.deleted_at is not None, "the row was not closed"
    assert not Path(row.path).exists(), "the copy outlived the delivery"
    assert row.deleted_at - row.created_at < timedelta(
        seconds=30
    ), "the file was deleted minutes later — cleanup must be immediate"


def test_cleanup_removes_everything_past_three_hours() -> None:
    """Rows and bytes older than the TTL are gone; fresh ones stay."""
    folder = uploads_dir()
    old_row_file = folder / "old_a.txt"
    fresh_file = folder / "fresh_b.txt"
    stray_old = folder / "orphan.bin"
    stray_new = folder / "keep.bin"
    for path in (old_row_file, fresh_file, stray_old, stray_new):
        path.write_bytes(b"x")

    stale = (timezone.now() - timedelta(hours=TEMP_TTL_HOURS + 1)).timestamp()
    os.utime(old_row_file, (stale, stale))
    os.utime(stray_old, (stale, stale))

    old_row = TempFile.objects.create(path=str(old_row_file), user_id="1", platform="bale")
    fresh_row = TempFile.objects.create(path=str(fresh_file), user_id="1", platform="bale")
    TempFile.objects.filter(pk=old_row.pk).update(
        created_at=timezone.now() - timedelta(hours=TEMP_TTL_HOURS + 1)
    )

    # A dry run only reports: nothing may disappear yet.
    call_command("cleanup_temp_files", "--dry-run")
    assert old_row_file.is_file() and TempFile.objects.filter(pk=old_row.pk).exists()

    call_command("cleanup_temp_files")

    assert not old_row_file.exists(), "the old file survived the cleanup"
    assert not TempFile.objects.filter(pk=old_row.pk).exists(), "the old row survived"
    assert fresh_file.is_file(), "a fresh file was deleted too early"
    assert TempFile.objects.filter(pk=fresh_row.pk).exists(), "a fresh row was deleted"
    assert not stray_old.exists(), "an orphan older than the TTL was left behind"
    assert stray_new.is_file(), "a fresh stray file was swept"


def test_cleanup_never_touches_files_outside_media_uploads(tmp_path) -> None:
    """The command deletes only what it parked itself."""
    outside = tmp_path / "elsewhere.txt"
    outside.write_bytes(b"x")
    guard = TempFile.objects.create(path=str(outside), user_id="1", platform="bale")
    TempFile.objects.filter(pk=guard.pk).update(
        created_at=timezone.now() - timedelta(hours=TEMP_TTL_HOURS + 1)
    )

    call_command("cleanup_temp_files")

    assert outside.exists(), "the cleanup deleted a file it did not park"
    assert not TempFile.objects.filter(pk=guard.pk).exists(), "the stale row was kept"

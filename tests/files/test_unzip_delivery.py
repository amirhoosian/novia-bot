"""Telegram delivery of UNZIP results.

The key rule: UNZIP must never deliver a ZIP. A single extracted file is
sent directly, up to ten files are sent individually, and more than ten
files produce a clear explanation instead of a ZIP fallback.
"""

from __future__ import annotations

import io
import zipfile
from unittest.mock import MagicMock, patch

import pytest

from apps.files.commands import _deliver
from apps.files.projects import unzip_archive, zip_files
from apps.files.services import FileResult

pytestmark = pytest.mark.django_db


def _make_zip(entries: list[tuple[str, bytes]]) -> bytes:
    """Build a ZIP in memory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in entries:
            archive.writestr(name, blob)
    return buffer.getvalue()


class _Progress:
    """Minimal progress stub recording the calls the delivery layer makes."""

    def __init__(self) -> None:
        self.deleted = False
        self.finished: list = []
        self.line = "✅ انجام شد"

    def uploading(self) -> None:
        pass

    def delete(self) -> bool:
        self.deleted = True
        return True

    def done_line(self) -> str:
        return self.line

    def finish(self, text, markup=None):
        self.finished.append(text)


def _make_handler():
    """A handler whose connector uploads are captured."""
    handler = MagicMock()
    handler.platform_name = "telegram"
    handler.send_screen = MagicMock()
    return handler


@pytest.fixture
def sent():
    """Capture the payloads handed to ``_send_binary``."""
    with patch("apps.files.commands._send_binary") as sender:
        yield sender


def _deliver_result(handler, result: FileResult, name: str = "archive.zip"):
    """Run ``_deliver`` with a patched connector and progress."""
    progress = _Progress()
    with (
        patch("apps.files.commands.Progress", return_value=progress),
        patch("apps.bridge.keyboards.after_result_ikb", return_value={}),
        patch("apps.files.commands._send_binary") as sender,
    ):
        _deliver(handler, "chat", progress, action="unzip", handle="1", result=result, name=name)
    return sender


def _sent_files(sender) -> list:
    """The ``FileResult`` payloads the delivery layer sent."""
    return [call.args[2] for call in sender.call_args_list]


def test_single_file_is_sent_directly() -> None:
    result = unzip_archive(_make_zip([("photo.jpg", b"\xff\xd8\xffDATA")]), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    files = _sent_files(sender)
    assert [f.filename for f in files] == ["photo.jpg"]
    assert files[0].data == b"\xff\xd8\xffDATA"
    assert files[0].mime_type != "application/zip"


def test_multiple_files_are_sent_individually() -> None:
    entries = [("a.jpg", b"A"), ("b.pdf", b"%PDF-B"), ("c.txt", b"C")]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    assert sorted(f.filename for f in _sent_files(sender)) == ["a.jpg", "b.pdf", "c.txt"]


def test_exactly_ten_files_are_sent_individually() -> None:
    entries = [(f"file_{i:02d}.txt", f"c{i}".encode()) for i in range(10)]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    assert len(_sent_files(sender)) == 10


def test_more_than_ten_files_never_sends_a_zip() -> None:
    """The delivery layer must not re-package many files into a ZIP."""
    entries = [(f"file_{i:02d}.txt", f"c{i}".encode()) for i in range(15)]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    assert _sent_files(sender) == []


def test_more_than_ten_files_sends_a_persian_explanation() -> None:
    entries = [(f"file_{i:02d}.txt", f"c{i}".encode()) for i in range(12)]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    assert _sent_files(sender) == []
    assert handler.send_screen.called
    body = handler.send_screen.call_args[0][1]
    assert "12" in body
    assert "استخراج" in body


def test_nested_paths_are_flattened_for_delivery() -> None:
    """Nested archive members are delivered with their base name only."""
    entries = [("docs/report.pdf", b"%PDF-1"), ("images/pic.png", b"\x89PNG")]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    assert sorted(f.filename for f in _sent_files(sender)) == ["pic.png", "report.pdf"]


def test_malicious_paths_cannot_escape_delivery() -> None:
    """Archive members with traversal paths are flattened before delivery."""
    entries = [("../../evil.txt", b"pwned"), ("/abs/evil2.txt", b"pwned2"), ("ok.txt", b"fine")]
    result = unzip_archive(_make_zip(entries), "archive.zip")
    handler = _make_handler()
    sender = _deliver_result(handler, result)

    names = [f.filename for f in _sent_files(sender)]
    assert sorted(names) == ["evil.txt", "evil2.txt", "ok.txt"]
    for name in names:
        assert "/" not in name and "\\" not in name


def test_zip_creation_still_preserves_extensions() -> None:
    """ZIP creation must keep the original filenames and extensions."""
    packed = zip_files(
        [("photo.jpg", b"1"), ("document.pdf", b"2"), ("report.xlsx", b"3")], "out.zip"
    )
    with zipfile.ZipFile(io.BytesIO(packed.data or b"")) as archive:
        assert sorted(archive.namelist()) == ["document.pdf", "photo.jpg", "report.xlsx"]

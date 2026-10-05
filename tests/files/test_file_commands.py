"""The bot commands around the offline file tools."""

from unittest.mock import patch

import pytest

from apps.files.commands import PendingActionStore, handle_document
from apps.files.models import FileAction, UploadedFile
from apps.files.services import FileToolError
from apps.files.tools import help_text, run_text_action, save_result

from .helpers import (
    make_handler,
    make_pdf,
    progress_says,
)

pytestmark = pytest.mark.django_db


class TestFileCommands:
    """The bot commands around the offline tools."""

    def teardown_method(self) -> None:
        PendingActionStore.clear("bale", "2")
        PendingActionStore.clear("bale", "2")

    def test_files_help_lists_all_actions(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/files")
        assert "ابزارهای آفلاین" in sent[0]
        for action in FileAction.values:
            assert f"/{action}" in sent[0]

    def test_help_text_mentions_every_action(self) -> None:
        text = help_text()
        for action in FileAction.values:
            assert f"/{action}" in text

    def test_upper_with_inline_text(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/upper hello")
        assert "HELLO" in sent[0]

    def test_upper_waits_for_message(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/upper")
        assert "متن خود را بفرستید" in sent[0]
        from apps.files.commands import handle_plain_text

        assert handle_plain_text(handler, "1", "2", "hello") is True
        assert "HELLO" in sent[1]

    def test_wordcount_inline(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/wordcount یک دو سه")
        assert "کلمات: 3" in sent[0]

    def test_extract_waits_for_file(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/extract")
        assert "فایل PDF/DOCX/TXT" in sent[0]
        pending = PendingActionStore.get("bale", "2")
        assert pending is not None
        assert (pending.action, pending.argument, pending.stage) == (
            "extract",
            "",
            PendingActionStore.STAGE_READY,
        )
        assert pending.file_id == "", "nothing was sent yet, so nothing is stored"

    def test_convert_remembers_target(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/convert pdf")
        pending = PendingActionStore.get("bale", "2")
        assert pending is not None
        assert (pending.action, pending.argument, pending.stage) == (
            "convert",
            "pdf",
            PendingActionStore.STAGE_READY,
        )

    def test_document_without_pending_action(self) -> None:
        handler, sent = make_handler()

        with patch("apps.files.commands._download", return_value=(b"hi", "a.txt", "text/plain")):
            assert handle_document(handler, "1", "2", {"file_id": "f1"}) is True
        assert "در حال دانلود از تلگرام" in sent[0]
        assert "دریافت شد" in " ".join(sent)
        assert UploadedFile.objects.filter(user_id="2").count() == 1

    def test_document_runs_pending_action(self) -> None:
        handler, sent = make_handler()

        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=("سلام دنیا".encode(), "a.txt", "text/plain"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert any("متن استخراج شد" in m for m in sent)
        assert UploadedFile.objects.filter(action="extract").count() == 1

    def test_document_without_file_id(self) -> None:
        handler, sent = make_handler()

        assert handle_document(handler, "1", "2", {}) is False

    def test_download_failure_is_graceful(self, stub_connector) -> None:
        handler, sent = make_handler()

        handler.handle_command("1", "2", "/extract")
        with patch("apps.files.commands._download", side_effect=FileToolError("خطا")):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "خطا")

    def test_unsupported_file_is_graceful(self, stub_connector) -> None:
        handler, sent = make_handler()

        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=(b"\x00\x01", "a.exe", "application/octet-stream"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "پشتیبانی نمی‌شود")

    def test_binary_result_is_uploaded(self) -> None:
        handler, sent = make_handler()

        handler.handle_command("1", "2", "/convert pdf")
        with patch("apps.files.commands._download", return_value=(b"hello", "a.txt", "text/plain")):
            with patch("apps.platforms.registry.get_connector") as conn:
                handle_document(handler, "1", "2", {"file_id": "f1"})
        assert conn.return_value.upload_file.called

    def test_merge_collects_then_finalizes(self) -> None:
        handler, sent = make_handler()

        with patch(
            "apps.files.commands._download",
            return_value=(make_pdf("A"), "a.pdf", "application/pdf"),
        ):
            handler.handle_command("1", "2", "/merge")
            handle_document(handler, "1", "2", {"file_id": "f1"})
        with patch(
            "apps.files.commands._download",
            return_value=(make_pdf("B"), "b.pdf", "application/pdf"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f2"})
        assert PendingActionStore.merge_count("bale", "2") == 2
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", "2", "/merge")
        assert PendingActionStore.merge_count("bale", "2") == 0

    def test_merge_without_files(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/merge")
        assert any("بفرستید" in m for m in sent)

    def test_save_result_row(self) -> None:
        result = run_text_action(FileAction.UPPER, "x")
        row = save_result(
            user_id="9",
            platform="bale",
            file_ref="f",
            filename="a.txt",
            mime_type="text/plain",
            size=1,
            action=FileAction.UPPER,
            result=result,
        )
        assert row.user_id == "9"
        assert row.result_summary

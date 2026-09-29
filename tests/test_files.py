"""Tests for the offline (no-AI) file tools."""

import io
import zlib
from unittest.mock import patch

import pytest

from apps.bridge.commands import BaleCommandHandler
from apps.files.commands import PendingActionStore
from apps.files.models import FileAction, UploadedFile
from apps.files.services import (
    FileToolError,
    compress_text,
    count_chars,
    dedupe_lines,
    extract_text,
    to_lower,
    to_upper,
    trim_spaces,
    word_count,
)
from apps.files.tools import (
    help_text,
    run_file_action,
    run_text_action,
    save_result,
)

pytestmark = pytest.mark.django_db

SAMPLE = "سلام دنیا\nاین یک تست است\nسلام دنیا"


def make_pdf(text: str = "Hello PDF") -> bytes:
    """Build a tiny single-page PDF containing ``text`` (offline, via reportlab)."""
    from apps.files.services import text_to_pdf

    return text_to_pdf(text)


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Bale handler that records outgoing messages."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    return handler, sent


class TestTextTools:
    """Pure standard-library text transformations."""

    def test_word_count(self) -> None:
        stats = word_count("سلام دنیا این یک تست است")
        assert stats["words"] == 6
        assert stats["characters"] > 0
        assert stats["lines"] == 1

    def test_word_count_multi_line(self) -> None:
        assert word_count("a b\nc d")["lines"] == 2

    def test_upper(self) -> None:
        assert to_upper("hello") == "HELLO"

    def test_lower(self) -> None:
        assert to_lower("HELLO") == "hello"

    def test_trim(self) -> None:
        assert trim_spaces("a   b  \n  c  ") == "a b\nc"

    def test_count_chars(self) -> None:
        assert count_chars("aXbXc", "X")["occurrences"] == 2
        assert count_chars("abc")["characters"] == 3

    def test_dedupe_lines(self) -> None:
        clean, removed = dedupe_lines(SAMPLE)
        assert removed == 1
        assert clean.count("سلام دنیا") == 1

    def test_compress_text(self) -> None:
        assert zlib.decompress(compress_text("x" * 1000)) == b"x" * 1000


class TestRunTextAction:
    """The dispatcher used by the bot commands."""

    def test_wordcount_action(self) -> None:
        result = run_text_action(FileAction.WORDCOUNT, "یک دو سه")
        assert "کلمات: 3" in result.text

    def test_upper_action(self) -> None:
        assert run_text_action(FileAction.UPPER, "hi").text == "HI"

    def test_lower_action(self) -> None:
        assert run_text_action(FileAction.LOWER, "HI").text == "hi"

    def test_trim_action(self) -> None:
        assert run_text_action(FileAction.TRIM, "a   b").text == "a b"

    def test_count_action(self) -> None:
        result = run_text_action(FileAction.COUNT, "aXbXc", "X")
        assert "2 بار" in result.text

    def test_dedupe_action(self) -> None:
        result = run_text_action(FileAction.DEDUPE, SAMPLE)
        assert "1 خط تکراری" in result.summary

    def test_empty_text_raises(self) -> None:
        with pytest.raises(FileToolError):
            run_text_action(FileAction.UPPER, "   ")

    def test_unknown_action_raises(self) -> None:
        with pytest.raises(FileToolError):
            run_text_action("nope", "text")


class TestFileTools:
    """Real file operations, still fully offline."""

    def test_extract_txt(self) -> None:
        text = extract_text("سلام".encode(), "note.txt")
        assert text == "سلام"

    def test_extract_pdf(self) -> None:
        result = run_file_action(FileAction.EXTRACT, make_pdf("Hello PDF"), "a.pdf")
        assert "Hello PDF" in result.text

    def test_extract_unsupported_type(self) -> None:
        with pytest.raises(FileToolError):
            extract_text(b"\x00\x01\x02", "file.exe")

    def test_convert_to_pdf(self) -> None:
        result = run_file_action(FileAction.CONVERT, b"hello world", "a.txt", "pdf")
        assert result.data[:5] == b"%PDF-"
        assert result.filename.endswith(".pdf")

    def test_convert_to_docx(self) -> None:
        result = run_file_action(FileAction.CONVERT, b"hello", "a.txt", "docx")
        assert result.data[:2] == b"PK"
        assert roundtrip_docx(result.data) == "hello"

    def test_convert_to_txt(self) -> None:
        result = run_file_action(FileAction.CONVERT, b"hello", "a.txt", "txt")
        assert result.data == b"hello"

    def test_convert_unknown_target(self) -> None:
        with pytest.raises(FileToolError):
            run_file_action(FileAction.CONVERT, b"hello", "a.txt", "xyz")

    def test_merge_pdfs(self) -> None:
        from apps.files.tools import merge_uploaded

        result = merge_uploaded([("a.pdf", make_pdf("A")), ("b.pdf", make_pdf("B"))])
        assert result.data[:5] == b"%PDF-"
        assert result.stats["files"] == 2
        assert result.stats["pages"] == 2

    def test_merge_without_files(self) -> None:
        from apps.files.tools import merge_uploaded

        with pytest.raises(FileToolError):
            merge_uploaded([])

    def test_split_pdf(self) -> None:
        result = run_file_action(FileAction.SPLIT, make_pdf("S"), "a.pdf", "1")
        assert result.mime_type == "application/zip"
        assert result.stats["parts"] == 1

    def test_compress_pdf(self) -> None:
        result = run_file_action(FileAction.COMPRESS, make_pdf("C" * 200), "a.pdf")
        assert result.data[:5] == b"%PDF-"
        assert result.stats["after"] <= result.stats["before"]

    def test_split_bad_pdf(self) -> None:
        with pytest.raises(FileToolError):
            run_file_action(FileAction.SPLIT, b"not a pdf", "a.pdf", "1")

    def test_ocr_graceful_without_tesseract(self) -> None:
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (60, 20), "white").save(buffer, format="PNG")
        with patch("pytesseract.image_to_string", side_effect=OSError("no tesseract")):
            with pytest.raises(FileToolError) as exc:
                run_file_action(FileAction.OCR, buffer.getvalue(), "a.png")
        assert "Tesseract" in str(exc.value)

    def test_ocr_returns_text(self) -> None:
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (60, 20), "white").save(buffer, format="PNG")
        with patch("pytesseract.image_to_string", return_value="سلام"):
            result = run_file_action(FileAction.OCR, buffer.getvalue(), "a.png")
        assert result.text == "سلام"


def roundtrip_docx(data: bytes) -> str:
    """Read back a generated .docx and return its text."""
    import docx

    document = docx.Document(io.BytesIO(data))
    return "\n".join(p.text for p in document.paragraphs)


class TestFileCommands:
    """The bot commands around the offline tools."""

    def teardown_method(self) -> None:
        PendingActionStore._store.clear()
        PendingActionStore._merge.clear()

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
        assert "ارسال کنید" in sent[0]
        assert PendingActionStore.get("bale", "2") == ("extract", "")

    def test_convert_remembers_target(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "2", "/convert pdf")
        assert PendingActionStore.get("bale", "2") == ("convert", "pdf")

    def test_document_without_pending_action(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        with patch("apps.files.commands._download", return_value=(b"hi", "a.txt", "text/plain")):
            assert handle_document(handler, "1", "2", {"file_id": "f1"}) is True
        assert "در حال پردازش" in sent[0]
        assert "دریافت شد" in sent[1]
        assert UploadedFile.objects.filter(user_id="2").count() == 1

    def test_document_runs_pending_action(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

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
        from apps.files.commands import handle_document

        assert handle_document(handler, "1", "2", {}) is False

    def test_download_failure_is_graceful(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        handler.handle_command("1", "2", "/extract")
        with patch("apps.files.commands._download", side_effect=FileToolError("خطا")):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert any("خطا" in m for m in sent)

    def test_unsupported_file_is_graceful(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=(b"\x00\x01", "a.exe", "application/octet-stream"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert any("پشتیبانی نمی‌شود" in m for m in sent)

    def test_binary_result_is_uploaded(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        handler.handle_command("1", "2", "/convert pdf")
        with patch("apps.files.commands._download", return_value=(b"hello", "a.txt", "text/plain")):
            with patch("apps.platforms.registry.get_connector") as conn:
                handle_document(handler, "1", "2", {"file_id": "f1"})
        assert conn.return_value.upload_file.called

    def test_merge_collects_then_finalizes(self) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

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

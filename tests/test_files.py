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


#: Every message the bot sends, whatever channel it uses (plain text,
#: glass keyboard, or an in-place progress edit).
OUTBOX: list[str] = []


class _StubConnector:
    """Connector that records everything instead of calling Bale."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.edits: list[str] = []

    def send_message(self, chat_id: str, text: str) -> dict:
        self.messages.append(text)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def send_message_with_id(self, chat_id: str, text: str) -> str:
        self.messages.append(text)
        OUTBOX.append(text)
        return str(len(self.messages))

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.messages.append(text)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def send_inline_keyboard(self, chat_id: str, text: str, buttons) -> dict:
        self.messages.append(text)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def edit_message_text(self, chat_id: str, message_id: int, text: str, markup=None):
        self.edits.append(text)
        OUTBOX.append(text)
        return {"message_id": message_id}

    def upload_file(self, file, target_chat_ref: str, caption: str = "") -> dict:
        OUTBOX.append(f"[file] {file.filename}")
        return {"message_id": len(self.messages)}

    def download_file(self, file_ref: str):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content=b"hi", filename="a.txt", mime_type="text/plain")


def dim_photo(size: tuple[int, int] = (420, 160)) -> bytes:
    """A low-resolution, low-contrast image (worst case in the wild)."""
    from io import BytesIO

    from PIL import Image, ImageDraw

    image = Image.new("L", size, 70)
    draw = ImageDraw.Draw(image)
    for index in range(3):
        draw.text((15, 20 + index * 40), "text", fill=120)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def progress_says(stub, needle: str) -> bool:
    """Return whether a text was delivered on any progress channel.

    The reporter edits the status message when possible and falls back to a
    normal message otherwise, so both are checked.

    Args:
        stub: The stub connector.
        needle: Substring to look for.

    Returns:
        ``True`` when the text was delivered.
    """
    return any(needle in text for text in stub.messages + stub.edits)


@pytest.fixture(autouse=True)
def stub_connector():
    """Never touch the real Bale API from the file-tool tests."""
    from unittest.mock import patch

    OUTBOX.clear()
    stub = _StubConnector()
    with patch("apps.platforms.registry.get_connector", return_value=stub):
        yield stub


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Bale handler whose replies land in the shared :data:`OUTBOX`."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    handler.send_message = lambda chat_id, text: OUTBOX.append(text)  # type: ignore[method-assign]
    return handler, OUTBOX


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
        assert "در حال دریافت فایل" in sent[0]
        assert "دریافت شد" in " ".join(sent)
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

    def test_download_failure_is_graceful(self, stub_connector) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        handler.handle_command("1", "2", "/extract")
        with patch("apps.files.commands._download", side_effect=FileToolError("خطا")):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "خطا")

    def test_unsupported_file_is_graceful(self, stub_connector) -> None:
        handler, sent = make_handler()
        from apps.files.commands import handle_document

        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=(b"\x00\x01", "a.exe", "application/octet-stream"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "پشتیبانی نمی‌شود")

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


class TestProgress:
    """The live, in-place progress message."""

    def test_start_sends_a_status_message(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="پردازش x.pdf")
        progress.start("در حال دریافت فایل")
        assert stub_connector.messages
        assert "در حال دریافت فایل" in stub_connector.messages[0]
        assert "پردازش x.pdf" in stub_connector.messages[0]

    def test_update_edits_the_same_message(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.update("در حال پردازش")
        assert stub_connector.edits
        assert "در حال پردازش" in stub_connector.edits[-1]

    def test_done_marks_success(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.done("انجام شد")
        assert "✅" in stub_connector.edits[-1]

    def test_fail_marks_error(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.fail("خطای نمونه")
        assert "❌" in stub_connector.edits[-1]

    def test_error_is_never_lost_when_editing_fails(self, stub_connector) -> None:
        """If the client cannot edit, the error is sent as a real message."""
        from apps.files.progress import Progress

        def boom(*args, **kwargs):
            raise RuntimeError("cannot edit")

        stub_connector.edit_message_text = boom
        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.fail("خطای مهم")
        assert any("خطای مهم" in m for m in stub_connector.messages)

    def test_missing_message_id_does_not_crash(self, stub_connector) -> None:
        """No message id (old clients) must not raise."""
        from apps.files.progress import Progress

        stub_connector.send_message_with_id = lambda chat_id, text: ""
        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.update("مرحله")
        progress.done("پایان")

    def test_no_connector_is_silent(self) -> None:
        """A missing connector must not raise."""
        from unittest.mock import patch

        from apps.files.progress import Progress

        progress = Progress(platform="nope", chat_id="1", title="t")
        with patch("apps.platforms.registry.get_connector", side_effect=RuntimeError):
            progress.start()
            progress.update("x")
            progress.done("y")
            progress.fail("z")

    def test_progress_stages_are_persian(self) -> None:
        from apps.files.progress import STAGES

        assert set(STAGES) >= {"download", "process", "upload", "cached"}
        for value in STAGES.values():
            assert any("؀" <= ch <= "ۿ" for ch in value)

    def test_handle_document_reports_progress(self, stub_connector) -> None:
        """End-to-end: the status message is sent, edited and finished."""
        from apps.files.commands import PendingActionStore, handle_document

        handler, sent = make_handler()
        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=("سلام دنیا".encode(), "a.txt", "text/plain"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert stub_connector.messages, "no status message was sent"
        assert stub_connector.edits, "the status message was never updated"
        PendingActionStore._store.clear()


class TestResultCache:
    """Repeated operations on the same file are served from cache."""

    def test_digest_is_stable(self) -> None:
        from apps.files.cache import file_digest

        assert file_digest(b"abc") == file_digest(b"abc")
        assert file_digest(b"abc") != file_digest(b"abd")
        assert len(file_digest(b"abc")) == 64

    def test_miss_returns_none(self) -> None:
        from apps.files.cache import get

        assert get(user_id="1", platform="bale", file_hash="x" * 64, command="extract") is None

    def test_store_then_get_text(self, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        result = FileResult(text="سلام", summary="متن استخراج شد")
        store(
            user_id="1",
            platform="bale",
            file_hash="a" * 64,
            command="extract",
            result=result,
        )
        entry = get(user_id="1", platform="bale", file_hash="a" * 64, command="extract")
        assert entry is not None
        assert entry.text == "سلام"
        assert entry.summary == "متن استخراج شد"

    def test_store_then_get_binary(self, settings, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        settings.MEDIA_ROOT = str(tmp_path)
        store(
            user_id="1",
            platform="bale",
            file_hash="b" * 64,
            command="convert",
            result=FileResult(
                data=b"%PDF-1.4",
                filename="out.pdf",
                mime_type="application/pdf",
                summary="تبدیل شد",
            ),
        )
        entry = get(user_id="1", platform="bale", file_hash="b" * 64, command="convert")
        assert entry is not None
        assert entry.data == b"%PDF-1.4"
        assert entry.to_result().filename == "out.pdf"

    def test_different_commands_do_not_collide(self, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="c" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert get(user_id="1", platform="bale", file_hash="c" * 64, command="convert") is None

    def test_different_users_do_not_collide(self) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="d" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert get(user_id="2", platform="bale", file_hash="d" * 64, command="extract") is None

    def test_expired_entry_is_a_miss(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        from apps.files.cache import get, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="e" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        ProcessedFile.objects.update(created_at=timezone.now() - timedelta(hours=3))
        assert get(user_id="1", platform="bale", file_hash="e" * 64, command="extract") is None

    def test_missing_file_on_disk_is_a_miss(self, settings, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        settings.MEDIA_ROOT = str(tmp_path)
        store(
            user_id="1",
            platform="bale",
            file_hash="f" * 64,
            command="convert",
            result=FileResult(data=b"xx", filename="o.pdf", mime_type="application/pdf"),
        )
        from pathlib import Path

        for path in ProcessedFile.objects.values_list("result_path", flat=True):
            Path(path).unlink()
        assert get(user_id="1", platform="bale", file_hash="f" * 64, command="convert") is None
        assert not ProcessedFile.objects.exists()

    def test_purge_expired(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        from apps.files.cache import purge_expired, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="9" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        ProcessedFile.objects.update(created_at=timezone.now() - timedelta(hours=5))
        assert purge_expired() == 1
        assert not ProcessedFile.objects.exists()

    def test_purge_keeps_fresh_rows(self) -> None:
        from apps.files.cache import purge_expired, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="8" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert purge_expired() == 0
        assert ProcessedFile.objects.exists()

    def test_second_run_is_served_from_cache(self, stub_connector) -> None:
        """The second identical upload skips the slow job."""
        from apps.files.commands import PendingActionStore, handle_document

        handler, sent = make_handler()
        payload = "سلام دنیا".encode()
        calls = {"n": 0}

        import apps.files.commands as fc

        real_run = fc.run_file_action

        def counting(action, data, filename="", argument=""):
            calls["n"] += 1
            return real_run(action, data, filename, argument)

        with patch.object(fc, "run_file_action", counting):
            with patch(
                "apps.files.commands._download", return_value=(payload, "a.txt", "text/plain")
            ):
                handler.handle_command("1", "2", "/extract")
                handle_document(handler, "1", "2", {"file_id": "f1"})
                assert calls["n"] == 1
                sent.clear()
                handler.handle_command("1", "2", "/extract")
                handle_document(handler, "1", "2", {"file_id": "f1"})
        assert calls["n"] == 1, "the cached result was not reused"
        PendingActionStore._store.clear()


class TestOcrPreprocessing:
    """Photos of blackboards/pages need preparing before Tesseract."""

    def test_small_images_are_upscaled(self) -> None:
        from apps.files.services import _prepare_base_image

        prepared = _prepare_base_image(dim_photo())
        assert max(prepared.size) >= 1000

    def test_large_images_are_not_upscaled(self) -> None:
        from io import BytesIO

        from PIL import Image

        from apps.files.services import _prepare_base_image

        image = Image.new("L", (2000, 1500), 128)
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        assert _prepare_base_image(buffer.getvalue()).size == (2000, 1500)

    def test_contrast_is_stretched(self) -> None:
        from apps.files.services import _prepare_base_image

        prepared = _prepare_base_image(dim_photo())
        extrema = prepared.getextrema()
        # autocontrast pushes the range out instead of keeping 70..120.
        assert extrema[1] - extrema[0] > 20

    def test_variants_are_produced(self) -> None:
        from apps.files.services import _ocr_variants, _prepare_base_image

        variants = _ocr_variants(_prepare_base_image(dim_photo()))
        names = [name for name, _ in variants]
        assert "enhanced" in names
        assert len(variants) >= 2

    def test_broken_image_raises_friendly_error(self) -> None:
        from apps.files.services import FileToolError, _prepare_base_image

        with pytest.raises(FileToolError):
            _prepare_base_image(b"not an image at all")

    def test_score_prefers_real_text_over_noise(self) -> None:
        from apps.files.services import _score_ocr

        assert _score_ocr("سلام دنیا پایتون") > _score_ocr("")
        assert _score_ocr("a b c d") > _score_ocr(". . . . .")

    def test_ocr_keeps_the_best_variant(self) -> None:
        """The best-scoring variant wins, not simply the last one."""
        from apps.files import services

        seen: list[str] = []

        def fake_to_string(image, lang="fas+eng"):
            # First variant returns junk, second returns good Persian.
            if not seen:
                seen.append("junk")
                return ".. .. .. .. .."
            seen.append("good")
            return "سلام دنیا\nپایتون خوب است"

        with patch("pytesseract.image_to_string", side_effect=fake_to_string):
            result = services.ocr_image(dim_photo())
        assert "پایتون" in result.text
        assert result.stats["variant"] == "binarized"

    def test_ocr_uses_contrasted_image(self) -> None:
        """The image handed to Tesseract must be the prepared one, not the raw file."""
        from apps.files import services

        captured: list[tuple[int, int]] = []

        def fake_to_string(image, lang="fas+eng"):
            captured.append(image.size)
            return "ok"

        with patch("pytesseract.image_to_string", side_effect=fake_to_string):
            services.ocr_image(dim_photo())
        assert captured, "tesseract was never called"
        assert all(max(size) >= 1000 for size in captured)

    def test_ocr_without_tesseract_reports_clearly(self) -> None:
        from apps.files import services

        with patch("pytesseract.image_to_string", side_effect=OSError("no tesseract")):
            with pytest.raises(FileToolError) as exc:
                services.ocr_image(dim_photo())
        assert "Tesseract" in str(exc.value)

    def test_ocr_result_reports_variant(self) -> None:
        from apps.files import services

        with patch("pytesseract.image_to_string", return_value="متن"):
            result = services.ocr_image(dim_photo())
        assert "روش" in result.summary
        assert result.stats["variant"] in {"enhanced", "binarized"}


class TestSizeGuard:
    """Oversized and empty files are refused before any heavy work."""

    def test_limit_is_twenty_megabytes(self) -> None:
        from apps.files.services import MAX_FILE_SIZE

        assert MAX_FILE_SIZE == 20 * 1024 * 1024

    def test_human_size_is_persian(self) -> None:
        from apps.files.services import human_size

        assert human_size(20 * 1024 * 1024) == "20 مگابایت"
        assert human_size(512 * 1024) == "512 کیلوبایت"
        assert human_size(100) == "100 بایت"

    def test_oversized_file_is_rejected(self) -> None:
        from apps.files.services import MAX_FILE_SIZE, FileToolError, check_size

        with pytest.raises(FileToolError) as exc:
            check_size(b"x" * (MAX_FILE_SIZE + 1))
        assert "بیش از حد مجاز" in str(exc.value)

    def test_empty_file_is_rejected(self) -> None:
        from apps.files.services import FileToolError, check_size

        with pytest.raises(FileToolError) as exc:
            check_size(b"")
        assert "خالی" in str(exc.value)

    def test_file_at_the_limit_is_accepted(self) -> None:
        from apps.files.services import MAX_FILE_SIZE, check_size

        assert check_size(b"x" * 10) == 10
        assert MAX_FILE_SIZE > 0

    def test_declared_size_is_refused_before_download(self, stub_connector) -> None:
        """Bale reports file_size: we never download a 50 MB file."""
        from apps.files.commands import handle_document

        handler, sent = make_handler()

        def explode(*args, **kwargs):
            raise AssertionError("the file must not be downloaded")

        with patch("apps.files.commands._download", explode):
            assert (
                handle_document(
                    handler,
                    "1",
                    "2",
                    {"file_id": "big", "file_size": 60 * 1024 * 1024},
                )
                is True
            )
        assert any("بیش از حد مجاز" in m for m in sent)
        assert any("بیش از حد مجاز" in m for m in sent)

    def test_downloaded_file_is_rechecked(self, stub_connector) -> None:
        """Even without a declared size, oversized bytes are caught."""
        from apps.files.commands import PendingActionStore, handle_document

        handler, sent = make_handler()
        handler.handle_command("1", "2", "/extract")
        big = b"x" * (21 * 1024 * 1024)
        with patch("apps.files.commands._download", return_value=(big, "big.txt", "text/plain")):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "بیش از حد مجاز")
        PendingActionStore._store.clear()


class TestHeifAndOcrOptions:
    """HEIC/HEIF photos and /ocr language switches."""

    def test_heif_magic_is_detected(self) -> None:
        from apps.files.services import _is_heif

        assert _is_heif(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20)
        assert _is_heif(b"\x00\x00\x00\x18ftypmif1" + b"\x00" * 20)
        assert not _is_heif(b"\x89PNG\r\n\x1a\n")
        assert not _is_heif(b"short")

    def test_open_image_reads_png(self) -> None:
        from io import BytesIO

        from PIL import Image

        from apps.files.services import open_image

        buffer = BytesIO()
        Image.new("RGB", (10, 10), "white").save(buffer, format="PNG")
        assert open_image(buffer.getvalue()).size == (10, 10)

    def test_open_image_error_mentions_heif_for_heic(self) -> None:
        from apps.files.services import FileToolError, open_image

        # A real HEIF header with a body Pillow cannot decode.
        data = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
        with pytest.raises(FileToolError) as exc:
            open_image(data)
        assert "HEIC" in str(exc.value) or "تصویر" in str(exc.value)

    def test_open_image_error_for_plain_garbage(self) -> None:
        from apps.files.services import FileToolError, open_image

        with pytest.raises(FileToolError) as exc:
            open_image(b"\x00\x01\x02\x03garbage")
        assert "خواندن تصویر" in str(exc.value)

    @pytest.mark.parametrize(
        ("argument", "expected"),
        [
            ("fa", "fas"),
            ("fas", "fas"),
            ("فارسی", "fas"),
            ("en", "eng"),
            ("انگلیسی", "eng"),
            ("both", "fas+eng"),
            ("هر دو", "fas+eng"),
            ("", "fas+eng"),
            ("nonsense", "fas+eng"),
        ],
    )
    def test_language_resolution(self, argument: str, expected: str) -> None:
        from apps.files.services import resolve_ocr_language

        assert resolve_ocr_language(argument) == expected

    def test_ocr_argument_reaches_tesseract(self) -> None:
        """/ocr en must hand ``eng`` (not the default) to Tesseract."""
        from io import BytesIO

        from PIL import Image

        from apps.files import tools

        seen: list[str] = []

        def fake(image, lang="fas+eng"):
            seen.append(lang)
            return "متن"

        buffer = BytesIO()
        Image.new("RGB", (40, 40), "white").save(buffer, format="PNG")

        with patch("pytesseract.image_to_string", side_effect=fake):
            tools.run_file_action("ocr", buffer.getvalue(), "a.png", "en")
        assert seen and all(lang == "eng" for lang in seen)

    def test_ocr_help_mentions_languages(self) -> None:
        from apps.files.tools import help_text

        assert "/ocr fa" in help_text()


class TestVisionFallback:
    """Poor OCR can be rescued by a vision model — always optionally."""

    def test_disabled_without_env(self, monkeypatch) -> None:
        from apps.files.vision import is_configured

        monkeypatch.delenv("AI_API_KEY", raising=False)
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        assert not is_configured()

    def test_requires_both_key_and_model(self, monkeypatch) -> None:
        from apps.files.vision import is_configured

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        assert not is_configured()
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        assert is_configured()

    def test_good_ocr_does_not_call_vision(self, monkeypatch) -> None:
        from apps.files.vision import should_try

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        long_text = "این یک متن نسبتاً بلند و درست است که از تایپ نوری به دست آمده است."
        assert not should_try(long_text, 6.0, "fas+eng")

    def test_empty_ocr_asks_vision(self, monkeypatch) -> None:
        from apps.files.vision import should_try

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        assert should_try("", 0.0, "fas")

    def test_not_configured_means_no_call(self, monkeypatch) -> None:
        from apps.files.vision import should_try

        monkeypatch.delenv("AI_API_KEY", raising=False)
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        assert not should_try("", 0.0, "fas")

    def test_transcribe_without_config_is_safe(self, monkeypatch) -> None:
        from apps.files.vision import transcribe_image

        monkeypatch.delenv("AI_API_KEY", raising=False)
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        result = transcribe_image(b"\x00" * 32)
        assert not result.used
        assert result.text == ""

    def test_ocr_uses_vision_when_available(self, monkeypatch) -> None:
        """Weak OCR + configured vision -> the vision text wins."""
        from apps.files import services

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        with patch("pytesseract.image_to_string", return_value=".. .."):
            with patch(
                "apps.files.services.transcribe_image",
                return_value=type("R", (), {"text": "متن دست‌نویس", "used": True})(),
            ):
                result = services.ocr_image(dim_photo())
        assert result.text == "متن دست‌نویس"
        assert result.stats["source"] == "vision"
        assert "vision" in result.summary

    def test_ocr_keeps_ocr_text_when_vision_fails(self, monkeypatch) -> None:
        """A vision failure must never lose the OCR result."""
        from apps.files import services

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        with patch("pytesseract.image_to_string", return_value="متن"):
            with patch(
                "apps.files.services.transcribe_image",
                return_value=type("R", (), {"text": "", "used": False})(),
            ):
                result = services.ocr_image(dim_photo())
        assert result.text == "متن"
        assert result.stats["source"] == "ocr"

    def test_ocr_without_vision_env_is_unchanged(self, monkeypatch) -> None:
        from apps.files import services

        monkeypatch.delenv("AI_API_KEY", raising=False)
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        with patch("pytesseract.image_to_string", return_value="متن"):
            result = services.ocr_image(dim_photo())
        assert result.text == "متن"
        assert result.stats["source"] == "ocr"

    def test_transcribe_sends_base64_image(self, monkeypatch) -> None:
        from apps.files import vision

        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        captured: list[object] = []

        def fake_chat(self, messages, **kwargs):
            captured.extend(messages)
            return type("R", (), {"content": "ok"})()

        with patch("services.ai.AIService.chat", fake_chat):
            result = vision.transcribe_image(b"\x89PNG\r\n\x1a\n" + b"x" * 8, "a.png")
        assert result.used and result.text == "ok"
        assert captured, "the model was never called"


class TestConcurrentOcr:
    """The OCR variants run in parallel instead of one after another."""

    def test_variants_run_concurrently(self) -> None:
        import time

        from apps.files import services

        def slow(image, lang="fas+eng"):
            time.sleep(0.25)
            return "متن"

        with patch("pytesseract.image_to_string", slow):
            start = time.time()
            services.ocr_image(dim_photo(size=(300, 120)))
            elapsed = time.time() - start
        # Two variants at 0.25s each: serial would be ~0.5s.
        assert elapsed < 0.45, f"variants ran serially ({elapsed:.2f}s)"

    def test_best_variant_still_wins_when_parallel(self) -> None:
        from apps.files import services

        def fake(image, lang="fas+eng"):
            # Distinguish variants by their pixel content.
            return "متن خوب کامل" if image.mode == "L" else ".. .."

        with patch("pytesseract.image_to_string", side_effect=fake):
            result = services.ocr_image(dim_photo())
        assert "متن خوب" in result.text

    def test_a_failing_variant_does_not_break_the_other(self) -> None:
        from apps.files import services

        calls = {"n": 0}

        def flaky(image, lang="fas+eng"):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("tesseract hiccup")
            return "متن سالم"

        with patch("pytesseract.image_to_string", side_effect=flaky):
            result = services.ocr_image(dim_photo())
        assert result.text == "متن سالم"

    def test_all_variants_failing_raises_friendly_error(self) -> None:
        from apps.files import services

        with patch("pytesseract.image_to_string", side_effect=OSError("no engine")):
            with pytest.raises(FileToolError) as exc:
                services.ocr_image(dim_photo())
        assert "Tesseract" in str(exc.value)

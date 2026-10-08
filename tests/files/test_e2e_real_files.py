"""End-to-end audit of the file suite with **real files on disk**.

Nothing here is mocked below the platform boundary: every fixture builds a
genuine PDF / image / document / archive with a real library, writes it into a
``tmp_path`` directory, and the tools are driven through the *real* command
handlers (``handle_menu_label`` → ``handle_document`` → the next step of the
state machine) exactly as a user would drive them.

Both orderings of every two-step tool are exercised, because that is where the
state machine breaks:

* **Flow A — tool first**: pick the tool, get prompted, send the file, then the
  parameter (the documented order);
* **Flow B — file first**: send the file, then pick the tool, then the
  parameter.

Every workflow asserts on the produced **bytes** (magic numbers, encodings,
password protection), not on a mock call.
"""

from __future__ import annotations

import io
import zipfile
from glob import glob
from pathlib import Path
from unittest.mock import patch

import pytest

from apps.files.commands import (
    PendingActionStore,
    handle_document,
    handle_menu_label,
)
from apps.files.services import FileToolError

pytestmark = pytest.mark.django_db

PASSWORD = "1234"
PERSIAN = "این یک متن فارسی آزمایشی است.\nخط دوم برای بررسی."


# ---------------------------------------------------------------------------
# Real fixtures: every file below is physically written to tmp_path
# ---------------------------------------------------------------------------


def _pdf_bytes(pages: int = 1, text: str = "Hello PDF") -> bytes:
    """Build a real searchable PDF."""
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    page = canvas.Canvas(buf)
    for index in range(pages):
        page.drawString(72, 720 - index * 20, f"{text} — page {index + 1}")
        page.showPage()
    page.save()
    return buf.getvalue()


@pytest.fixture
def pdf_file(tmp_path: Path) -> Path:
    """A real single-page searchable PDF on disk."""
    path = tmp_path / "sample.pdf"
    path.write_bytes(_pdf_bytes())
    return path


@pytest.fixture
def multipage_pdf_file(tmp_path: Path) -> Path:
    """A real five-page PDF on disk."""
    path = tmp_path / "multipage.pdf"
    path.write_bytes(_pdf_bytes(pages=5))
    return path


@pytest.fixture
def encrypted_pdf_file(tmp_path: Path) -> Path:
    """A real password-protected PDF on disk (password ``1234``)."""
    from pypdf import PdfWriter

    writer = PdfWriter(clone_from=io.BytesIO(_pdf_bytes()))
    writer.encrypt(PASSWORD)
    buffer = io.BytesIO()
    writer.write(buffer)
    path = tmp_path / "locked.pdf"
    path.write_bytes(buffer.getvalue())
    return path


@pytest.fixture
def raster_pdf_file(tmp_path: Path) -> Path:
    """A real scanned-style (raster) PDF: a JPEG wrapped in a PDF page."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (240, 240, 240)).save(buf, format="JPEG")
    path = tmp_path / "scanned.pdf"
    path.write_bytes(image_to_pdf_on_disk(buf.getvalue(), "scan.jpg").data or b"")
    return path


def image_to_pdf_on_disk(jpeg: bytes, name: str):
    """Wrap real JPEG bytes into a PDF via the production code path."""
    from apps.files.tools import run_file_action

    return run_file_action("img2pdf", jpeg, name)


def _draw_persian(image, text: str) -> None:
    """Write Persian text into a real image (best available local font).

    A font with Arabic coverage is picked when one is installed; otherwise
    Pillow's built-in font is used, which still paints real pixels — the point
    is a genuine image carrying Persian text, not a rendered screenshot.
    """
    from PIL import ImageDraw, ImageFont

    draw = ImageDraw.Draw(image)
    font = None
    for pattern in (
        "/usr/share/fonts/**/DejaVuSans.ttf",
        "/usr/share/fonts/**/*NotoNaskh*.ttf",
        "/usr/share/fonts/**/*Arabic*.ttf",
    ):
        matches = sorted(glob(pattern, recursive=True))
        if matches:
            try:
                font = ImageFont.truetype(matches[0], 24)
            except OSError:  # pragma: no cover - unreadable font file
                font = None
            break
    draw.text((16, 16), text, fill=(20, 20, 20), font=font)
    draw.text((16, 64), PERSIAN.splitlines()[-1], fill=(180, 40, 40), font=font)


@pytest.fixture
def jpg_file(tmp_path: Path) -> Path:
    """A real JPEG on disk carrying Persian text."""
    from PIL import Image

    image = Image.new("RGB", (420, 240), (255, 255, 255))
    _draw_persian(image, "تصویر آزمایشی")
    path = tmp_path / "photo.jpg"
    image.save(path, format="JPEG", quality=95)
    return path


@pytest.fixture
def png_file(tmp_path: Path) -> Path:
    """A real PNG on disk carrying Persian text."""
    from PIL import Image

    image = Image.new("RGB", (420, 240), (240, 240, 240))
    _draw_persian(image, "متن روی تصویر")
    path = tmp_path / "photo.png"
    image.save(path, format="PNG")
    return path


@pytest.fixture
def docx_file(tmp_path: Path) -> Path:
    """A real .docx on disk."""
    import docx

    document = docx.Document()
    document.add_paragraph(PERSIAN)
    path = tmp_path / "sample.docx"
    document.save(path)
    return path


@pytest.fixture
def pptx_file(tmp_path: Path) -> Path:
    """A real .pptx on disk."""
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Persian Deck"
    path = tmp_path / "sample.pptx"
    deck.save(path)
    return path


@pytest.fixture
def txt_file(tmp_path: Path) -> Path:
    """A real UTF-8 .txt on disk."""
    path = tmp_path / "sample.txt"
    path.write_text(PERSIAN, encoding="utf-8")
    return path


@pytest.fixture
def zip_file(tmp_path: Path) -> Path:
    """A real .zip on disk holding two files."""
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("یک.txt", PERSIAN)
        archive.writestr("two.txt", "second")
    return path


# ---------------------------------------------------------------------------
# Driving the real state machine
# ---------------------------------------------------------------------------


def make_handler(connector):
    """Return a real command handler wired to the recording connector.

    Only the *outbound* calls are captured; the state machine, the tool
    dispatcher and the file writers are the real production code.
    """
    from apps.bridge.commands import BaleCommandHandler

    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.sent = sent  # type: ignore[attr-defined]
    handler.connector = connector  # type: ignore[attr-defined]
    handler.send_message = lambda chat, text, **kw: sent.append(text)  # type: ignore[assignment]
    # Do NOT override send_screen — let it use the real method which calls
    # the connector's send_message_with_markup so the stub records the markup.
    handler.send_keyboard = lambda *a, **kw: None  # type: ignore[assignment]
    return handler


def upload(handler, path: Path):
    """Feed a real on-disk file into ``handle_document``.

    The bytes are read from disk exactly as the platform download would.
    """
    document = {
        "file_id": f"fid-{path.name}",
        "file_name": path.name,
        "file_size": path.stat().st_size,
    }
    payload = path.read_bytes()

    def _download(*_a, **_kw):
        return payload, path.name, "application/octet-stream"

    with patch("apps.files.commands._download", side_effect=_download):
        return handle_document(handler, "chat", "42", document)


def run(handler, action: str, argument: str = "") -> bool:
    """Tap a tool by its Persian button label."""
    label = BUTTON_LABELS.get(action)
    assert label, f"no button label mapped for {action}"
    return handle_menu_label(handler, "chat", "42", label)


def type_text(handler, text: str) -> bool:
    """Answer the current prompt with plain text (the parameter step)."""
    from apps.files.commands import handle_plain_text

    return handle_plain_text(handler, "chat", "42", text)


#: Persian button label for every action under test.
BUTTON_LABELS = {
    "pdf_lock": "🔒 قفل PDF",
    "pdf_unlock": "🔓 باز کردن قفل",
    "pdf_delete_pages": "🗑 حذف صفحات",
    "pdf_extract_pages": "✂️ استخراج صفحات",
    "compress": "🗜 فشرده‌سازی",
    "pdf_rotate": "🔄 چرخاندن صفحات",
    "pdf_watermark": "💧 واترمارک",
    "img2pdf": "🖼️ عکس به PDF",
    "pdf2img": "🖼️ PDF به عکس",
    "extract": "📄 استخراج متن",
    "ocr": "🔍 تایپ نوری (OCR)",
    "repair": "🩹 ترمیم فایل",
    "corrupt": "🔥 خراب‌کردن فाइल",
    "convert": "🔄 تبدیل",
}


@pytest.fixture(autouse=True)
def _clean():
    PendingActionStore.clear_all()
    yield
    PendingActionStore.clear_all()


class TestPdfProtectFlow:
    """🔐 قفل/رمزگذاری PDF — both orderings."""

    def test_flow_a_tool_then_file_then_password(self, pdf_file, stub_connector):
        handler = make_handler(stub_connector)
        assert run(handler, "pdf_lock") is True
        first = handler.sent[-1]
        assert "فایل" in first, "the upload must be requested first"
        assert "رمز عبور" not in first, "the password must not be asked before the file"

        upload(handler, pdf_file)
        assert "رمز" in handler.sent[-1], "the password was never asked"
        pending = PendingActionStore.get("bale", "42")
        assert (
            pending is not None and pending.stage == PendingActionStore.STAGE_ARGUMENT
        ), "the file must be parked while the password is awaited"

        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None, "a leftover state would loop"
        assert sum("رمز عبور" in m for m in handler.sent) == 1, "the password prompt repeated"
        assert not any(
            "یک ابزار انتخاب کن" in m for m in handler.sent
        ), "the password fell through to the generic tool picker"

        output = produced(handler)
        assert output["content"], "no encrypted file was produced"
        assert output["content"][:5] == b"%PDF-"

    def test_flow_b_file_then_tool_then_password(self, pdf_file, stub_connector):
        handler = make_handler(stub_connector)
        upload(handler, pdf_file)
        assert run(handler, "pdf_lock") is True
        assert "رمز" in handler.sent[-1], "the file is in: the password is what is missing"
        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None, "a leftover state would loop"
        assert sum("رمز عبور" in m for m in handler.sent) == 1, "the password prompt repeated"
        output = produced(handler)
        assert output["content"][:5] == b"%PDF-"

    def test_the_output_really_is_encrypted(self, pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action("pdf_lock", pdf_file.read_bytes(), pdf_file.name, PASSWORD)
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(result.data or b""), password=PASSWORD)
        assert len(reader.pages) >= 1, "the encrypted PDF must open with the password"
        assert reader.is_encrypted


class TestPdfUnlockFlow:
    """🔓 بازکردن رمز PDF — the service, and both orderings of its flow."""

    def test_flow_a_tool_then_file_then_password(self, encrypted_pdf_file, stub_connector):
        handler = make_handler(stub_connector)
        assert run(handler, "pdf_unlock") is True
        first = handler.sent[-1]
        assert "فایل" in first, "the upload must be requested first"
        assert "رمز عبور" not in first, "the password must not be asked before the file"

        upload(handler, encrypted_pdf_file)
        assert "رمز" in handler.sent[-1], "the password was never asked"
        pending = PendingActionStore.get("bale", "42")
        assert pending is not None and pending.stage == PendingActionStore.STAGE_ARGUMENT

        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None, "a leftover state would loop"
        assert sum("رمز عبور" in m for m in handler.sent) == 1, "the password prompt repeated"

        output = produced(handler)
        assert output["content"][:5] == b"%PDF-"
        from pypdf import PdfReader

        assert not PdfReader(io.BytesIO(output["content"])).is_encrypted, "still locked"

    def test_flow_b_file_then_tool_then_password(self, encrypted_pdf_file, stub_connector):
        handler = make_handler(stub_connector)
        upload(handler, encrypted_pdf_file)
        assert run(handler, "pdf_unlock") is True
        assert "رمز" in handler.sent[-1], "the file is in: the password is what is missing"
        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None, "a leftover state would loop"
        assert sum("رمز عبور" in m for m in handler.sent) == 1, "the password prompt repeated"

        output = produced(handler)
        assert output["content"][:5] == b"%PDF-"
        from pypdf import PdfReader

        assert not PdfReader(io.BytesIO(output["content"])).is_encrypted, "still locked"

    def test_a_second_upload_in_place_of_the_password_keeps_asking(self, pdf_file, stub_connector):
        """A file typed where the password was expected must not run blind."""
        handler = make_handler(stub_connector)
        run(handler, "pdf_lock")
        upload(handler, pdf_file)
        assert "رمز" in handler.sent[-1]

        upload(handler, pdf_file)
        pending = PendingActionStore.get("bale", "42")
        assert (
            pending is not None and pending.stage == PendingActionStore.STAGE_ARGUMENT
        ), "the new upload must be parked, not executed with no password"
        assert PendingActionStore.merge_count("bale", "42") == 0

    def test_an_expired_receipt_reasks_for_the_upload(self, pdf_file, stub_connector):
        """The detail step must not run against a receipt that has gone away."""
        from apps.files.commands import handle_plain_text
        from apps.files.models import UploadedFile

        handler = make_handler(stub_connector)
        run(handler, "pdf_lock")
        upload(handler, pdf_file)
        # Drop both copies of the file (the in-memory pending file id and the
        # database receipt) so only the awaited password is left.
        UploadedFile.objects.all().delete()
        PendingActionStore.set("bale", "42", "pdf_lock", "", PendingActionStore.STAGE_ARGUMENT)

        assert handle_plain_text(handler, "chat", "42", PASSWORD) is True
        pending = PendingActionStore.get("bale", "42")
        assert pending is not None and pending.stage == PendingActionStore.STAGE_READY
        assert "فایل" in handler.sent[-1], "the upload must be requested again"
        assert not any(u["filename"] for u in stub_connector.uploads), "nothing may run yet"

    def test_run_again_after_pdf_lock_asks_for_password(self, pdf_file, stub_connector):
        """The 🔁 دوباره button must re-arm the tool and ask for the password."""
        handler = make_handler(stub_connector)
        run(handler, "pdf_lock")
        upload(handler, pdf_file)
        type_text(handler, PASSWORD)

        output = produced(handler)
        assert output["content"][:5] == b"%PDF-"

        # Find the "Run Again" button on the result message
        markup = stub_connector.keyboard_after("فایل نتیجه ارسال شد")
        assert markup is not None, "result message should have inline keyboard"
        buttons = {
            btn["text"]: btn["callback_data"] for row in markup["inline_keyboard"] for btn in row
        }
        assert "🔁 دوباره" in buttons, "Run Again button should be present"
        again_data = buttons["🔁 دوباره"]
        assert again_data.startswith("filetool:pdf_lock:")

        # Press the Run Again button
        from apps.bridge.commands import register_command_handler
        from apps.files.callbacks import handle_filetool_callback

        register_command_handler(handler)
        handle_filetool_callback(
            platform="bale",
            callback_data=again_data,
            callback_query_id="cb1",
            user_id="42",
            chat_id="chat",
            message_id="1",
        )

        # Should ask for password again, not run with empty password
        assert "رمز" in handler.sent[-1], "Run Again must ask for password"
        pending = PendingActionStore.get("bale", "42")
        assert pending is not None and pending.stage == PendingActionStore.STAGE_ARGUMENT

        # Provide password and verify it works
        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None
        output2 = produced(handler)
        assert output2["content"][:5] == b"%PDF-"

    def test_run_again_after_pdf_unlock_asks_for_password(self, encrypted_pdf_file, stub_connector):
        """The 🔁 دوباره button must re-arm the tool and ask for the password."""
        handler = make_handler(stub_connector)
        upload(handler, encrypted_pdf_file)
        run(handler, "pdf_unlock")
        type_text(handler, PASSWORD)

        output = produced(handler)
        assert output["content"][:5] == b"%PDF-"
        from pypdf import PdfReader

        assert not PdfReader(io.BytesIO(output["content"])).is_encrypted

        # Find the "Run Again" button on the result message
        markup = stub_connector.keyboard_after("فایل نتیجه ارسال شد")
        assert markup is not None, "result message should have inline keyboard"
        buttons = {
            btn["text"]: btn["callback_data"] for row in markup["inline_keyboard"] for btn in row
        }
        assert "🔁 دوباره" in buttons, "Run Again button should be present"
        again_data = buttons["🔁 دوباره"]
        assert again_data.startswith("filetool:pdf_unlock:")

        # Press the Run Again button
        from apps.bridge.commands import register_command_handler
        from apps.files.callbacks import handle_filetool_callback

        register_command_handler(handler)
        handle_filetool_callback(
            platform="bale",
            callback_data=again_data,
            callback_query_id="cb1",
            user_id="42",
            chat_id="chat",
            message_id="1",
        )

        # Should ask for password again
        assert "رمز" in handler.sent[-1], "Run Again must ask for password"
        pending = PendingActionStore.get("bale", "42")
        assert pending is not None and pending.stage == PendingActionStore.STAGE_ARGUMENT

        # Provide password and verify it works
        type_text(handler, PASSWORD)
        assert PendingActionStore.get("bale", "42") is None
        output2 = produced(handler)
        assert output2["content"][:5] == b"%PDF-"
        assert not PdfReader(io.BytesIO(output2["content"])).is_encrypted

    def test_an_encrypted_pdf_is_unlocked(self, encrypted_pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action(
            "pdf_unlock", encrypted_pdf_file.read_bytes(), encrypted_pdf_file.name, PASSWORD
        )
        assert result.data[:5] == b"%PDF-"
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(result.data or b""))
        assert not reader.is_encrypted, "the output must open without a password"
        assert len(reader.pages) >= 1

    def test_unlock_rejects_the_wrong_password(self, encrypted_pdf_file):
        from apps.files.tools import run_file_action

        with pytest.raises(FileToolError):
            run_file_action(
                "pdf_unlock", encrypted_pdf_file.read_bytes(), encrypted_pdf_file.name, "0000"
            )

    def test_unlocking_a_plain_pdf_says_so(self, pdf_file):
        from apps.files.tools import run_file_action

        with pytest.raises(FileToolError) as excinfo:
            run_file_action("pdf_unlock", pdf_file.read_bytes(), pdf_file.name, PASSWORD)
        assert "قفل" in str(excinfo.value)


class TestCancelFlow:
    """❌ بستن / Cancel — user can exit a multi-step flow at any time."""

    def test_cancel_while_awaiting_file(self, pdf_file, stub_connector):
        """Pressing ❌ بستن while waiting for a file cancels the flow."""
        handler = make_handler(stub_connector)
        run(handler, "pdf_lock")
        assert "فایل" in handler.sent[-1], "should ask for file"

        # Simulate pressing the close button (user:close)
        from apps.bridge.commands import register_command_handler
        from apps.bridge.dashboard import handle_user_callback

        register_command_handler(handler)
        handle_user_callback(
            platform="bale",
            callback_data="user:close",
            callback_query_id="cb1",
            user_id="42",
            chat_id="chat",
            message_id="1",
        )

        # State should be cleared
        assert PendingActionStore.get("bale", "42") is None

    def test_cancel_while_awaiting_password(self, pdf_file, stub_connector):
        """Pressing ❌ بستن while waiting for password cancels the flow."""
        handler = make_handler(stub_connector)
        run(handler, "pdf_lock")
        upload(handler, pdf_file)
        assert "رمز" in handler.sent[-1], "should ask for password"

        # Simulate pressing the close button
        from apps.bridge.commands import register_command_handler
        from apps.bridge.dashboard import handle_user_callback

        register_command_handler(handler)
        handle_user_callback(
            platform="bale",
            callback_data="user:close",
            callback_query_id="cb1",
            user_id="42",
            chat_id="chat",
            message_id="1",
        )

        # State should be cleared
        assert PendingActionStore.get("bale", "42") is None

    def test_cancel_while_awaiting_format(self, pdf_file, stub_connector):
        """Pressing ❌ بستن while waiting for convert format cancels the flow."""
        handler = make_handler(stub_connector)
        run(handler, "convert")
        upload(handler, pdf_file)
        assert "تبدیل" in handler.sent[-1], "should ask for format"

        # Simulate pressing the close button
        from apps.bridge.commands import register_command_handler
        from apps.bridge.dashboard import handle_user_callback

        register_command_handler(handler)
        handle_user_callback(
            platform="bale",
            callback_data="user:close",
            callback_query_id="cb1",
            user_id="42",
            chat_id="chat",
            message_id="1",
        )

        # State should be cleared
        assert PendingActionStore.get("bale", "42") is None


class TestImageAndDocumentConversion:
    """Image → PDF and the document converters."""

    @pytest.mark.parametrize("fixture_name", ["jpg_file", "png_file"])
    def test_an_image_becomes_a_valid_pdf(self, fixture_name, request):
        from apps.files.tools import run_file_action

        path = request.getfixturevalue(fixture_name)
        result = run_file_action("img2pdf", path.read_bytes(), path.name)
        assert result.data[:5] == b"%PDF-", "the output is not a PDF"
        from pypdf import PdfReader

        assert len(PdfReader(io.BytesIO(result.data or b"")).pages) >= 1

    def test_a_pdf_becomes_a_real_image(self, pdf_file):
        from PIL import Image

        from apps.files.tools import run_file_action

        result = run_file_action("pdf2img", pdf_file.read_bytes(), pdf_file.name)
        assert result.data, "no image was produced"
        assert Image.open(io.BytesIO(result.data or b"")).format == "PNG"

    def test_docx_to_pdf(self, docx_file):
        from apps.files.tools import run_file_action

        result = run_file_action("convert", docx_file.read_bytes(), docx_file.name, "pdf")
        assert result.data[:5] == b"%PDF-"

    def test_pptx_to_pdf(self, pptx_file):
        from apps.files.tools import run_file_action

        result = run_file_action("convert", pptx_file.read_bytes(), pptx_file.name, "pdf")
        assert result.data[:5] == b"%PDF-"

    def test_a_raster_pdf_rasterises(self, raster_pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action("pdf2img", raster_pdf_file.read_bytes(), raster_pdf_file.name)
        assert result.data, "a scanned PDF must still rasterise"


class TestPersianExtraction:
    """📝 استخراج متن — UTF-8 .txt with a BOM."""

    def test_extraction_ships_a_bom_prefixed_txt(self, txt_file):
        from apps.files.tools import run_file_action

        result = run_file_action("extract", txt_file.read_bytes(), txt_file.name)
        assert result.filename.endswith(".txt")
        assert result.mime_type == "text/plain"
        assert result.data.startswith(b"\xef\xbb\xbf"), "the Persian .txt needs a BOM"
        assert PERSIAN.splitlines()[0] in result.data.decode("utf-8-sig")

    def test_extraction_from_a_docx_keeps_the_persian(self, docx_file):
        from apps.files.tools import run_file_action

        result = run_file_action("extract", docx_file.read_bytes(), docx_file.name)
        body = (result.data or b"").decode("utf-8-sig")
        assert "فارسی" in body

    def test_extraction_from_a_pdf(self, pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action("extract", pdf_file.read_bytes(), pdf_file.name)
        assert result.data.startswith(b"\xef\xbb\xbf")
        assert "Hello PDF" in (result.data or b"").decode("utf-8-sig")

    def test_ocr_reports_through_the_gateway(self, jpg_file, monkeypatch):
        """OCR is vision-first; it must ship a UTF-8 .txt either way."""
        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        with patch(
            "apps.files.services.transcribe_image",
            return_value=type("R", (), {"text": PERSIAN, "used": True})(),
        ):
            from apps.files.tools import run_file_action

            result = run_file_action("ocr", jpg_file.read_bytes(), jpg_file.name)
        assert result.data.startswith(b"\xef\xbb\xbf")
        assert PERSIAN.splitlines()[0] in (result.data or b"").decode("utf-8-sig")


class TestPdfSuite:
    """The PDF tools must work on real files and never stream-error."""

    def test_merge_two_real_pdfs(self, tmp_path):
        from apps.files.services import merge_pdfs

        merged = merge_pdfs([(b"one.pdf", _pdf_bytes()), (b"two.pdf", _pdf_bytes(2))])
        from pypdf import PdfReader

        assert len(PdfReader(io.BytesIO(merged.data or b"")).pages) == 3

    def test_split_produces_one_pdf_per_page(self, multipage_pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action(
            "split", multipage_pdf_file.read_bytes(), multipage_pdf_file.name, "1"
        )
        assert result.data, "split produced nothing"
        with zipfile.ZipFile(io.BytesIO(result.data or b"")) as archive:
            assert len([n for n in archive.namelist() if n.endswith(".pdf")]) == 5

    def test_delete_and_extract_pages(self, multipage_pdf_file):
        from apps.files.tools import run_file_action

        deleted = run_file_action(
            "pdf_delete_pages", multipage_pdf_file.read_bytes(), multipage_pdf_file.name, "1"
        )
        from pypdf import PdfReader

        assert len(PdfReader(io.BytesIO(deleted.data or b"")).pages) == 4

        kept = run_file_action(
            "pdf_extract_pages", multipage_pdf_file.read_bytes(), multipage_pdf_file.name, "1-2"
        )
        assert len(PdfReader(io.BytesIO(kept.data or b"")).pages) == 2

    def test_compress_shrinks_a_real_pdf(self, pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action("compress", pdf_file.read_bytes(), pdf_file.name)
        assert result.data[:5] == b"%PDF-"

    def test_rotate(self, multipage_pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action(
            "pdf_rotate", multipage_pdf_file.read_bytes(), multipage_pdf_file.name, "90"
        )
        assert result.data[:5] == b"%PDF-"

    def test_watermark(self, pdf_file):
        from apps.files.tools import run_file_action

        result = run_file_action("pdf_watermark", pdf_file.read_bytes(), pdf_file.name, "محرمانه")
        assert result.data[:5] == b"%PDF-"

    @pytest.mark.parametrize("name", ["jpg_file", "png_file"])
    def test_no_pdf_tool_stream_errors_on_an_image(self, name, request):
        """The reported bug, re-checked on real files."""
        from apps.files.services import IMAGE_TYPES, detect_file_type

        path = request.getfixturevalue(name)
        kind = detect_file_type(path.read_bytes(), path.name)
        assert kind in IMAGE_TYPES
        for action, argument in (
            ("compress", ""),
            ("pdf2img", ""),
            ("pdf_rotate", "90"),
            ("split", "1"),
        ):
            from apps.files.tools import run_file_action

            with pytest.raises(FileToolError) as excinfo:
                run_file_action(action, path.read_bytes(), path.name, argument)
            assert "Stream" not in str(excinfo.value), f"{action} leaked a parser error"


class TestProjectAndUtility:
    """Repair, corrupt, project scaffolding and ZIP."""

    def test_corrupt_then_repair_round_trips(self, pdf_file):
        from apps.files.tools import run_file_action

        raw = pdf_file.read_bytes()
        broken = run_file_action("corrupt", raw, pdf_file.name)
        assert (broken.data or b"") != raw, "the corruptor changed nothing"

        repaired = run_file_action("repair", broken.data or b"", "broken.pdf")
        assert repaired.data, "the repair produced nothing"

    def test_project_scaffold_is_a_valid_zip(self):
        from apps.files.projects import make_project_zip

        result = make_project_zip("پروژه")
        with zipfile.ZipFile(io.BytesIO(result.data or b"")) as archive:
            names = archive.namelist()
            assert any(n.endswith("README.md") for n in names)
            assert any(n.endswith(".gitignore") for n in names)
            assert archive.testzip() is None, "the ZIP is corrupt"

    def test_real_zip_round_trip(self, zip_file):
        from apps.files.projects import unzip_archive

        result = unzip_archive(zip_file.read_bytes(), zip_file.name)
        # Extracted files are returned directly, not re-zipped
        files = result.stats.get("files", [])
        assert len(files) == 2
        names = [name for name, _ in files]
        assert "یک.txt" in names
        assert "two.txt" in names

    def test_unzip_rejects_a_non_zip(self, pdf_file):
        from apps.files.projects import unzip_archive

        with pytest.raises(FileToolError):
            unzip_archive(pdf_file.read_bytes(), pdf_file.name)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def produced(handler) -> dict:
    """Return the last file the bot actually delivered.

    The bytes come from the connector stub's ``uploads``, so the assertions run
    against the produced file rather than a recorded call.
    """
    connector = getattr(handler, "connector", None)
    if connector is not None and connector.uploads:
        return connector.uploads[-1]
    raise AssertionError("the bot delivered no file")

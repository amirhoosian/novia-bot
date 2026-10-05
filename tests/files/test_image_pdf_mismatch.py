"""Regression: an image must never reach a PDF parser.

A user sent ``photo.jpg`` to a PDF-only tool and got the opaque
«Stream has ended unexpectedly». The type is now resolved from the **bytes**
before any parser runs, and the user gets the Persian retry notice from the
product spec instead of a library error.
"""

from __future__ import annotations

import io

import pytest

from apps.files.models import FileAction
from apps.files.services import FileToolError, detect_file_type, require_pdf
from apps.files.tools import run_file_action

#: The exact wording the spec mandates for an image sent to a PDF tool.
IMAGE_ERROR = "⚠️ مشکلی در دریافت یا پردازش فایل تصویر پیش آمد. لطفاً دوباره تلاش کنید."

#: Every PDF-only action that used to leak a parser error.
PDF_ONLY_ACTIONS = [
    (FileAction.COMPRESS, ""),
    (FileAction.PDF2IMG, ""),
    (FileAction.PDF_ROTATE, "90"),
    (FileAction.PDF_DELETE_PAGES, "1"),
    (FileAction.PDF_EXTRACT_PAGES, "1"),
    (FileAction.SPLIT, "1"),
    (FileAction.PDF_LOCK, "pw"),
    (FileAction.PDF_WATERMARK, "x"),
    (FileAction.PDF_IMAGES, ""),
]

_PIL_FMT = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}


def image(kind: str) -> bytes:
    """Return a real image of the given kind (jpg/png/webp)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (10, 120, 200)).save(buf, format=_PIL_FMT[kind])
    return buf.getvalue()


def pdf_bytes() -> bytes:
    """Return a real one-page PDF."""
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    page = canvas.Canvas(buf)
    page.drawString(100, 700, "hello")
    page.save()
    return buf.getvalue()


class TestTypeIdentification:
    """Images are recognised from their bytes, not their name."""

    @pytest.mark.parametrize("kind,expected", [("jpg", "jpg"), ("png", "png"), ("webp", "webp")])
    def test_the_images_are_detected(self, kind, expected) -> None:
        assert detect_file_type(image(kind), f"photo.{kind}") == expected

    def test_a_pdf_is_detected(self) -> None:
        assert detect_file_type(pdf_bytes(), "doc.pdf") == "pdf"

    def test_a_pdf_renamed_to_jpg_is_still_a_pdf(self) -> None:
        # The bytes win: a mis-named PDF must not be routed to the image path.
        assert detect_file_type(pdf_bytes(), "photo.jpg") == "pdf"


class TestGuard:
    """require_pdf is the single choke point."""

    def test_it_accepts_a_real_pdf(self) -> None:
        assert require_pdf(pdf_bytes(), "doc.pdf") == "pdf"

    @pytest.mark.parametrize("kind", ["jpg", "png", "webp"])
    def test_it_refuses_an_image_with_the_spec_message(self, kind) -> None:
        with pytest.raises(FileToolError) as excinfo:
            require_pdf(image(kind), f"photo.{kind}")
        assert str(excinfo.value) == IMAGE_ERROR

    def test_it_names_the_tool_for_a_non_image(self) -> None:
        with pytest.raises(FileToolError) as excinfo:
            require_pdf(b"just some text", "notes.txt", action="فشرده‌سازی PDF")
        assert "فشرده‌سازی PDF" in str(excinfo.value)
        assert "فقط برای فایل PDF" in str(excinfo.value)


class TestNoParserErrorsEscape:
    """No PDF-only action may surface a library error for an image."""

    @pytest.mark.parametrize("action,argument", PDF_ONLY_ACTIONS)
    def test_images_never_raise_a_parser_error(self, action, argument) -> None:
        for kind in ("jpg", "png"):
            try:
                run_file_action(action, image(kind), f"photo.{kind}", argument)
            except FileToolError as exc:
                # Either the spec message, or the image is converted instead.
                assert IMAGE_ERROR in str(exc) or "تصویر" in str(exc), str(exc)
            except Exception as exc:  # pragma: no cover - the regression itself
                pytest.fail(f"{action} leaked {type(exc).__name__}: {exc}")


class TestImageToPdf:
    """The image routes straight to a clean Pillow conversion."""

    @pytest.mark.parametrize("kind", ["jpg", "png"])
    def test_img2pdf_produces_a_real_pdf(self, kind) -> None:
        result = run_file_action(FileAction.IMG2PDF, image(kind), f"photo.{kind}")
        assert result.data and result.data[:5] == b"%PDF-"
        assert result.filename.endswith(".pdf")
        assert result.mime_type == "application/pdf"

    @pytest.mark.parametrize("kind", ["jpg", "png"])
    def test_convert_to_pdf_also_works(self, kind) -> None:
        result = run_file_action(FileAction.CONVERT, image(kind), f"photo.{kind}", "pdf")
        assert result.data and result.data[:5] == b"%PDF-"

    def test_pdf_images_on_an_image_returns_the_pdf_it_asked_for(self) -> None:
        # A photo has no embedded images; the user still gets it as a PDF
        # instead of a parser error.
        result = run_file_action(FileAction.PDF_IMAGES, image("jpg"), "photo.jpg")
        assert result.data and result.data[:5] == b"%PDF-"


class TestRealPdfsStillWork:
    """The guard must not break the actual PDF tools."""

    @pytest.mark.parametrize(
        "action,argument",
        [
            (FileAction.COMPRESS, ""),
            (FileAction.PDF2IMG, ""),
            (FileAction.PDF_ROTATE, "90"),
            (FileAction.PDF_EXTRACT_PAGES, "1"),
            (FileAction.SPLIT, "1"),
            (FileAction.PDF_LOCK, "pw"),
        ],
    )
    def test_a_real_pdf_passes_the_guard(self, action, argument) -> None:
        result = run_file_action(action, pdf_bytes(), "doc.pdf", argument)
        assert result.filename, f"{action} produced no file"

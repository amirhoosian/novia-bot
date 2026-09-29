"""File-level operations: extract, convert, merge, split, compress, ocr."""

import io
from unittest.mock import patch

import pytest

from apps.files.models import FileAction
from apps.files.services import FileToolError, extract_text
from apps.files.tools import run_file_action

from .helpers import (
    make_pdf,
    roundtrip_docx,
)

pytestmark = pytest.mark.django_db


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

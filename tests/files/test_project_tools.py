"""Persian-safe extraction, OCR via the vision gateway and the project tools.

Boundaries under test:

* **Persian .txt** — extraction and OCR always produce a downloadable UTF-8
  document (with a BOM, so Persian opens correctly on Windows) *and* a readable
  chat report, because Telegram truncates long RTL messages;
* **vision-first OCR** — the AI gateway is tried before any local engine, so
  Persian characters are read accurately without a system dependency;
* **project tools** — project ZIP, ZIP pack/unpack and batch renaming preserve
  Persian file names and refuse nonsense input.
"""

from __future__ import annotations

import io
import zipfile
from unittest.mock import patch

import pytest

from apps.files import services
from apps.files.models import FileAction
from apps.files.projects import (
    UTF8_BOM,
    batch_rename,
    extract_to_txt,
    make_project_zip,
    unzip_archive,
    zip_files,
)
from apps.files.services import FileToolError
from apps.files.tools import run_file_action

PERSIAN = "این یک متن فارسی است.\nخط دوم با کلمهٔ یکسان."


class TestPersianTxt:
    """The extracted text always travels as a document."""

    def test_the_payload_is_utf8_with_a_bom(self) -> None:
        payload = extract_to_txt(PERSIAN, "متن.txt")
        assert payload.startswith(UTF8_BOM), "Windows needs the BOM for Persian"
        body = payload.decode("utf-8-sig")
        assert "این یک متن فارسی است." in body

    def test_the_payload_records_the_source_and_line_count(self) -> None:
        body = extract_to_txt(PERSIAN, "گزارش.txt").decode("utf-8-sig")
        assert "منبع: گزارش.txt" in body
        assert "UTF-8" in body

    def test_extraction_ships_a_txt_and_keeps_the_full_text(self) -> None:
        result = run_file_action(FileAction.EXTRACT, PERSIAN.encode(), "a.txt")
        assert result.filename.endswith(".txt")
        assert result.mime_type == "text/plain"
        assert result.data and result.data.startswith(UTF8_BOM)
        # The full text is preserved for the cache and downstream text tools.
        assert result.text == PERSIAN
        # …and the chat gets a readable report.
        assert "متن استخراج شد" in result.summary

    def test_line_endings_are_normalised(self) -> None:
        body = extract_to_txt("a\r\nb\rc", "x.txt").decode("utf-8-sig")
        assert "\r" not in body


class TestVisionFirstOcr:
    """OCR prefers the gateway; local Tesseract is the fallback."""

    def _png(self) -> bytes:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (60, 20), "white").save(buf, format="PNG")
        return buf.getvalue()

    def test_the_gateway_is_used_before_any_local_engine(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        with patch(
            "apps.files.services.transcribe_image",
            return_value=type("R", (), {"text": "متن دقیق فارسی", "used": True})(),
        ):
            # A Tesseract call here would mean the local engine ran first.
            with patch("pytesseract.image_to_string", side_effect=AssertionError("local OCR used")):
                result = services.ocr_image(self._png(), filename="a.png")
        assert result.text == "متن دقیق فارسی"
        assert result.stats["source"] == "vision"
        assert result.filename.endswith(".txt")
        assert result.data and result.data.startswith(UTF8_BOM)

    def test_ocr_ships_a_txt_document(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_API_KEY", "k")
        monkeypatch.setenv("AI_VISION_MODEL", "gpt-4o")
        with patch(
            "apps.files.services.transcribe_image",
            return_value=type("R", (), {"text": "سلام", "used": True})(),
        ):
            result = services.ocr_image(self._png(), filename="a.png")
        assert result.mime_type == "text/plain"
        assert "متن تصویر استخراج شد" in result.summary

    def test_local_ocr_still_works_without_an_ai_key(self, monkeypatch) -> None:
        monkeypatch.delenv("AI_API_KEY", raising=False)
        monkeypatch.delenv("AI_VISION_MODEL", raising=False)
        with patch("pytesseract.image_to_string", return_value="متن محلی"):
            result = services.ocr_image(self._png(), filename="a.png")
        assert "متن محلی" in result.text


class TestProjectTools:
    """Project scaffolding, ZIP handling and batch renaming."""

    def test_the_project_zip_has_a_readme_and_a_gitignore(self) -> None:
        result = make_project_zip("پروژه من")
        with zipfile.ZipFile(io.BytesIO(result.data or b"")) as archive:
            names = archive.namelist()
            readme = archive.read("پروژه من/README.md").decode("utf-8-sig")
            gitignore = archive.read("پروژه من/.gitignore").decode()
        assert result.filename == "پروژه من.zip"
        assert "پروژه من/.gitignore" in names
        assert "پروژه من/src/.gitkeep" in names
        assert ".env" in gitignore, "secrets must be git-ignored"
        assert "پروژه من" in readme

    def test_zip_then_unzip_round_trips_persian_names(self) -> None:
        packed = zip_files([("گزارش.txt", "متن".encode()), ("صورت.pdf", b"%PDF-")], "out.zip")
        unpacked = unzip_archive(packed.data or b"", "out.zip")
        # Extracted files are returned directly, not re-zipped
        files = unpacked.stats.get("files", [])
        assert len(files) == 2
        names = [name for name, _ in files]
        assert "گزارش.txt" in names
        assert "صورت.pdf" in names

    def test_unzip_rejects_a_non_zip(self) -> None:
        with pytest.raises(FileToolError):
            unzip_archive(b"not a zip at all", "fake.zip")

    def test_unzip_single_file_never_returns_zip(self) -> None:
        """UNZIP of a single-file archive must return the actual file, not a ZIP."""
        packed = zip_files([("photo.jpg", b"\xff\xd8\xffJPEGDATA")], "archive.zip")
        result = unzip_archive(packed.data or b"", "archive.zip")
        # The result data must NOT be a ZIP archive
        assert result.data is not None
        assert not result.data.startswith(b"PK\x03\x04"), "UNZIP must not return a ZIP"
        assert result.filename == "photo.jpg"
        assert result.data == b"\xff\xd8\xffJPEGDATA"
        assert result.mime_type != "application/zip"

    def test_unzip_multiple_files_never_returns_zip(self) -> None:
        """UNZIP of a multi-file archive must expose files, not a ZIP."""
        packed = zip_files(
            [("a.jpg", b"\xff\xd8\xffA"), ("b.pdf", b"%PDF-B"), ("c.txt", b"hello")],
            "archive.zip",
        )
        result = unzip_archive(packed.data or b"", "archive.zip")
        # No binary payload — files are exposed via stats, not re-zipped
        assert result.data is None
        assert result.mime_type != "application/zip"
        files = result.stats.get("files", [])
        assert len(files) == 3
        names = sorted(name for name, _ in files)
        assert names == ["a.jpg", "b.pdf", "c.txt"]

    def test_unzip_many_files_never_returns_zip(self) -> None:
        """UNZIP of an archive with >10 files must not create a ZIP fallback."""
        entries = [(f"file_{i:02d}.txt", f"content-{i}".encode()) for i in range(15)]
        packed = zip_files(entries, "many.zip")
        result = unzip_archive(packed.data or b"", "many.zip")
        # No binary payload — no ZIP was created
        assert result.data is None
        assert result.mime_type != "application/zip"
        # All 15 files still exposed for delivery
        files = result.stats.get("files", [])
        assert len(files) == 15

    def test_batch_rename_applies_the_template(self) -> None:
        result = batch_rename([("عکس اول.jpg", b"a"), ("عکس دوم.jpg", b"b")], "{n}_{stem}")
        with zipfile.ZipFile(io.BytesIO(result.data or b"")) as archive:
            names = archive.namelist()
            mapping = archive.read("_rename_map.txt").decode("utf-8-sig")
        assert "01_عکس اول.jpg" in names
        assert "02_عکس دوم.jpg" in names
        assert "عکس اول.jpg" in mapping, "the old → new mapping must be shipped"

    def test_batch_rename_needs_at_least_one_file(self) -> None:
        with pytest.raises(FileToolError):
            batch_rename([], "{n}_{stem}")

    def test_the_new_actions_run_through_the_dispatcher(self) -> None:
        result = run_file_action(FileAction.PROJECT, b"", "پروژه", "تست")
        assert result.filename == "تست.zip"
        assert "README.md" in str(result.text) or result.data

    def test_every_new_action_has_help_text(self) -> None:
        from apps.files.tools import ACTION_HELP

        for action in (
            FileAction.PDF_IMAGES,
            FileAction.ZIP,
            FileAction.UNZIP,
            FileAction.PROJECT,
            FileAction.BATCH_RENAME,
        ):
            assert str(action) in ACTION_HELP, action

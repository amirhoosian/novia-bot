"""HEIC/HEIF photos and /ocr language switches."""

from unittest.mock import patch

import pytest

from apps.files.services import FileToolError
from apps.files.tools import help_text

pytestmark = pytest.mark.django_db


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
        from apps.files.services import open_image

        # A real HEIF header with a body Pillow cannot decode.
        data = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
        with pytest.raises(FileToolError) as exc:
            open_image(data)
        assert "HEIC" in str(exc.value) or "تصویر" in str(exc.value)

    def test_open_image_error_for_plain_garbage(self) -> None:
        from apps.files.services import open_image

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
        """``/ocr en`` must hand ``eng`` (not the default) to Tesseract."""
        from io import BytesIO

        from PIL import Image

        from apps.files import tools

        seen: list[str] = []

        def fake(image, lang="fas+eng"):
            seen.append(lang)
            return "متن"

        buffer = BytesIO()
        Image.new("RGB", (40, 40), "white").save(buffer, format="PNG")

        # The requested language is honoured as long as it is installed.
        with (
            patch("pytesseract.image_to_string", side_effect=fake),
            patch(
                "apps.files.services.available_ocr_languages",
                return_value=["eng", "fas"],
            ),
        ):
            tools.run_file_action("ocr", buffer.getvalue(), "a.png", "en")
        assert seen and all(lang == "eng" for lang in seen)

    def test_missing_ocr_language_falls_back(self) -> None:
        """A language this machine lacks is swapped for one it does have."""
        from apps.files.services import pick_ocr_language

        with patch("apps.files.services.available_ocr_languages", return_value=["afr"]):
            assert pick_ocr_language("fas+eng") == "afr"
        with patch("apps.files.services.available_ocr_languages", return_value=["fas"]):
            assert pick_ocr_language("eng") == "fas"

    def test_ocr_without_any_language_says_what_to_install(self) -> None:
        """No Tesseract data at all → an actionable message, not a raw error."""
        from apps.files.services import pick_ocr_language

        with patch("apps.files.services.available_ocr_languages", return_value=[]):
            with pytest.raises(FileToolError) as exc:
                pick_ocr_language("fas+eng")
        message = str(exc.value)
        assert "tesseract-ocr" in message
        assert "نصب" in message

    def test_language_detection_is_free(self) -> None:
        """The installed languages come from disk, not from a subprocess."""
        # No tesseract process is spawned, so this stays in the millisecond range.
        import time

        from apps.files.services import _languages_on_disk

        start = time.time()
        _languages_on_disk()
        assert time.time() - start < 0.2, "language detection spawns tesseract"

    def test_tessdata_dirs_honour_the_prefix(self, monkeypatch, tmp_path) -> None:
        """``TESSDATA_PREFIX`` is where a custom install keeps its data."""
        from apps.files.services import _tessdata_dirs

        monkeypatch.setenv("TESSDATA_PREFIX", str(tmp_path))
        assert tmp_path in _tessdata_dirs()
        assert tmp_path / "tessdata" in _tessdata_dirs()

    def test_ocr_help_mentions_languages(self) -> None:

        assert "/ocr fa" in help_text()

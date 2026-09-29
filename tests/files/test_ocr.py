"""OCR preprocessing for blackboard photos and parallel variants."""

from unittest.mock import patch

import pytest

from apps.files.services import FileToolError

from .helpers import (
    dim_photo,
)

pytestmark = pytest.mark.django_db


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

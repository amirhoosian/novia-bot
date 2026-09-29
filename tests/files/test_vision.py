"""Optional AI vision fallback when OCR cannot read the image."""

from unittest.mock import patch

import pytest

from .helpers import (
    dim_photo,
)

pytestmark = pytest.mark.django_db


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

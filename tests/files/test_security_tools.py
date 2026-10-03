"""Password protection, image watermarking and steganography tools."""

from __future__ import annotations

import io
import zipfile

import pytest

from apps.files.services import (
    FileToolError,
    archive_lock,
    archive_unlock,
    image_watermark,
    steg_hide,
    steg_reveal,
    text_to_pdf,
)
from apps.files.tools import ACTION_HELP, run_file_action

pytestmark = pytest.mark.django_db

PASSWORD = "رمز_من"


def png_bytes(size: int = 64) -> bytes:
    """Build a small solid-colour PNG in memory."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (size, size), (30, 60, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


class TestArchiveLock:
    """`/archive_lock` wraps any file in an AES-256 ZIP."""

    def test_lock_wraps_a_docx_in_an_encrypted_zip(self):
        original = b"PK\x03\x04 fake-docx-bytes" * 40
        result = archive_lock(original, "گزارش.docx", PASSWORD)
        assert result.filename == "گزارش_protected.zip"
        assert result.mime_type == "application/zip"
        assert result.data[:2] == b"PK"

    def test_locked_zip_cannot_be_opened_by_the_stdlib_without_crypto(self):
        result = archive_lock(b"data" * 100, "report.xlsx", PASSWORD)
        with zipfile.ZipFile(io.BytesIO(result.data)) as plain:
            names = plain.namelist()
        assert names == ["report.xlsx"]
        # The entry really is encrypted (bit 0 of the general-purpose flag).
        with zipfile.ZipFile(io.BytesIO(result.data)) as plain:
            assert plain.getinfo("report.xlsx").flag_bits & 0x1

    def test_lock_requires_a_password(self):
        with pytest.raises(FileToolError) as err:
            archive_lock(b"data", "a.txt", "   ")
        assert "رمز عبور" in str(err.value)

    def test_lock_refuses_an_empty_file(self):
        with pytest.raises(FileToolError):
            archive_lock(b"", "a.txt", PASSWORD)

    def test_unlock_returns_the_original_bytes(self):
        original = png_bytes(32)
        locked = archive_lock(original, "image.png", PASSWORD)
        opened = archive_unlock(locked.data, locked.filename, PASSWORD)
        assert opened.data == original
        assert opened.filename == "image.png"
        assert opened.mime_type == "image/png"

    def test_unlock_with_a_wrong_password_fails(self):
        locked = archive_lock(b"secret bytes", "a.txt", PASSWORD)
        with pytest.raises(FileToolError) as err:
            archive_unlock(locked.data, locked.filename, "اشتباه")
        assert "رمز عبور" in str(err.value)

    def test_unlock_of_plain_bytes_fails(self):
        with pytest.raises(FileToolError):
            archive_unlock(b"not a zip at all", "a.zip", PASSWORD)

    def test_roundtrip_through_the_dispatcher(self):
        locked = run_file_action("archive_lock", b"payload" * 50, "doc.docx", PASSWORD)
        opened = run_file_action("archive_unlock", locked.data, locked.filename, PASSWORD)
        assert opened.data == b"payload" * 50

    def test_unlock_without_password_asks_for_it(self):
        locked = archive_lock(b"payload", "a.txt", PASSWORD)
        with pytest.raises(FileToolError):
            archive_unlock(locked.data, locked.filename, "")


class TestImageWatermark:
    """`/img_watermark` tiles a translucent label over a picture."""

    def test_watermark_marks_a_jpeg(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (200, 120), (10, 10, 10)).save(buffer, format="JPEG")
        result = image_watermark(buffer.getvalue(), "نمونه", "photo.jpg")
        assert result.filename == "photo_marked.jpg"
        assert result.mime_type == "image/jpeg"
        assert result.data[:2] == b"\xff\xd8"

    def test_watermark_keeps_png_for_png_sources(self):
        result = image_watermark(png_bytes(), "DRAFT", "shot.png")
        assert result.filename == "shot_marked.png"
        assert result.data[:4] == b"\x89PNG"

    def test_watermark_requires_text(self):
        with pytest.raises(FileToolError) as err:
            image_watermark(png_bytes(), "  ", "a.png")
        assert "واترمارک" in str(err.value)


class TestSteganography:
    """`/steg_hide` and `/steg_reveal` hide a message in the picture's bits."""

    def test_hide_then_reveal_roundtrip(self):
        hidden = steg_hide(png_bytes(), "راز ۱۲۳", "cat.png")
        assert hidden.mime_type == "image/png"
        shown = steg_reveal(hidden.data)
        assert shown.text == "راز ۱۲۳"
        assert shown.stats["hidden_bytes"] == len("راز ۱۲۳".encode())

    def test_hidden_message_is_not_in_the_png_text_chunks(self):
        hidden = steg_hide(png_bytes(), "SENTINEL", "cat.png")
        assert b"SENTINEL" not in hidden.data

    def test_hide_requires_a_message(self):
        with pytest.raises(FileToolError):
            steg_hide(png_bytes(), "", "cat.png")

    def test_hide_rejects_a_message_longer_than_the_image(self):
        with pytest.raises(FileToolError) as err:
            steg_hide(png_bytes(8), "x" * 500, "tiny.png")
        assert "طولانی" in str(err.value)

    def test_reveal_of_a_clean_image(self):
        with pytest.raises(FileToolError) as err:
            steg_reveal(png_bytes())
        assert "پیام" in str(err.value)

    def test_reveal_of_a_tiny_image(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), (0, 0, 0)).save(buffer, format="PNG")
        with pytest.raises(FileToolError):
            steg_reveal(buffer.getvalue())


class TestWiring:
    """The new tools are reachable from commands, help and the menus."""

    @pytest.mark.parametrize(
        "action",
        ["archive_lock", "archive_unlock", "img_watermark", "steg_hide", "steg_reveal"],
    )
    def test_every_new_action_has_help_text(self, action: str) -> None:
        assert action in ACTION_HELP

    def test_new_actions_are_registered_in_the_command_layer(self) -> None:
        from apps.files.commands import FILE_ACTIONS, NEEDS_ARGUMENT
        from apps.files.models import FileAction

        assert {FileAction.ARCHIVE_LOCK, FileAction.STEG_REVEAL} <= FILE_ACTIONS
        assert {FileAction.ARCHIVE_LOCK, FileAction.STEG_HIDE} <= NEEDS_ARGUMENT
        assert set(FileAction.values) >= set(ACTION_HELP)

    def test_menu_labels_and_keyboard_stay_in_sync(self) -> None:
        from apps.bridge.keyboards import files_ikb
        from apps.files.commands import MENU_LABELS

        buttons = [
            (b.get("text", ""), str(b.get("callback_data", "")).removeprefix("act:f:"))
            for row in files_ikb().get("inline_keyboard", [])
            for b in row
        ]
        tools = [(text, action) for text, action in buttons if action in MENU_LABELS.values()]
        assert len(tools) == len(MENU_LABELS)
        for text, action in tools:
            assert MENU_LABELS.get(text) == action

    def test_pdf_tools_still_work(self) -> None:
        result = run_file_action("pdf_lock", text_to_pdf("سلام دنیا"), "a.pdf", PASSWORD)
        assert result.filename == "protected.pdf"

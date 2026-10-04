"""FILE_TOOLS_SUITE — the universal converter, the special tools, async runs.

Boundaries under test:

* **detection** — audio and Office containers are recognised from their bytes;
* **converter** — images → PNG/JPG/WEBP, PDF → JPG, XLSX/PPTX → TXT/CSV/PDF,
  TXT → XLSX/PPTX and audio → MP3/OGG/WAV (skipped without ``ffmpeg``);
* **corrupt/repair** — the corruptor makes a PDF and a ZIP unopenable, the
  repairer brings both back;
* **executor** — runs go through the pool with a deadline, and flag-off keeps
  the in-thread call;
* **wiring** — menu buttons, help text, hints, picker groups and the throttle.
"""

from __future__ import annotations

import io
import shutil
import time
import zipfile

import pytest

from apps.files import converters, executor
from apps.files.services import CONVERT_TARGETS, FileToolError, convert_file, detect_file_type
from apps.files.special import corrupt_file, repair_file

from .helpers import OUTBOX, make_handler, make_pdf

pytestmark = pytest.mark.django_db

FFMPEG = bool(shutil.which("ffmpeg"))


def png_bytes(size: tuple[int, int] = (40, 30), mode: str = "RGB") -> bytes:
    """Build a small PNG.

    Args:
        size: Width and height.
        mode: Pillow colour mode.

    Returns:
        The PNG bytes.
    """
    from PIL import Image

    buffer = io.BytesIO()
    Image.new(mode, size, (10, 200, 30) if mode == "RGB" else 128).save(buffer, format="PNG")
    return buffer.getvalue()


def xlsx_bytes(rows: list[list[str]] | None = None) -> bytes:
    """Build a small workbook.

    Args:
        rows: Cell values (defaults to a two-row sheet).

    Returns:
        The XLSX bytes.
    """
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "نمونه"
    for row in rows or [["نام", "نمره"], ["علی", "20"]]:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def pptx_bytes(lines: list[str] | None = None) -> bytes:
    """Build a small deck.

    Args:
        lines: Bullet lines (defaults to two).

    Returns:
        The PPTX bytes.
    """
    from pptx import Presentation

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    frame = slide.shapes.add_textbox(0, 0, 5_000_000, 3_000_000).text_frame
    frame.text = (lines or ["خط اول", "خط دوم"])[0]
    for line in (lines or ["خط اول", "خط دوم"])[1:]:
        frame.add_paragraph().text = line
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def wav_bytes(seconds: float = 0.2) -> bytes:
    """Build a tiny silent WAV (16 kHz mono).

    Args:
        seconds: Duration.

    Returns:
        The WAV bytes.
    """
    import math
    import struct
    import wave

    rate = 16_000
    frames = int(rate * seconds)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(
            b"".join(struct.pack("<h", int(3000 * math.sin(i / 20))) for i in range(frames))
        )
    return buffer.getvalue()


class TestDetection:
    """Audio and Office containers are recognised from their bytes."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            (b"OggS\x00\x02rest", "ogg"),
            (b"RIFF$\x00\x00\x00WAVEfmt ", "wav"),
            (b"ID3\x03\x00\x00\x00rest", "mp3"),
        ],
    )
    def test_audio_signatures(self, payload: bytes, expected: str) -> None:
        assert detect_file_type(payload) == expected

    def test_office_containers(self) -> None:
        assert detect_file_type(xlsx_bytes()) == "xlsx"
        assert detect_file_type(pptx_bytes()) == "pptx"

    def test_a_renamed_workbook_is_still_a_workbook(self) -> None:
        assert detect_file_type(xlsx_bytes(), "note.txt") == "xlsx"

    def test_the_converter_advertises_every_specified_format(self) -> None:
        for target in (
            "docx",
            "xlsx",
            "pptx",
            "png",
            "jpg",
            "webp",
            "pdf",
            "mp3",
            "ogg",
            "wav",
        ):
            assert target in CONVERT_TARGETS


class TestImageConversion:
    """Images convert into each other without an AI provider."""

    @pytest.mark.parametrize("target", ["png", "jpg", "webp"])
    def test_image_targets(self, target: str) -> None:
        result = convert_file(png_bytes(), "photo.png", target)
        assert result.data
        assert result.filename.endswith(f".{target}")

    def test_an_alpha_image_converts_to_jpeg(self) -> None:
        result = convert_file(png_bytes(mode="RGBA"), "logo.png", "jpg")
        assert result.data[:2] == b"\xff\xd8", "not a JPEG"

    def test_a_transparent_target_normalises_the_extension(self) -> None:
        assert convert_file(png_bytes(), "photo.png", ".JPEG").filename.endswith(".jpg")

    def test_an_unknown_image_target_is_refused(self) -> None:
        with pytest.raises(FileToolError):
            convert_file(png_bytes(), "photo.png", "tiff")


class TestDocumentConversion:
    """Office files convert to text-ish formats and back."""

    def test_xlsx_to_txt_keeps_the_cells(self) -> None:
        result = convert_file(xlsx_bytes(), "book.xlsx", "txt")
        assert "علی" in result.data.decode("utf-8")

    def test_xlsx_to_csv(self) -> None:
        result = convert_file(xlsx_bytes(), "book.xlsx", "csv")
        assert "علی" in result.data.decode("utf-8")

    def test_xlsx_to_pdf(self) -> None:
        result = convert_file(xlsx_bytes(), "book.xlsx", "pdf")
        assert result.data.startswith(b"%PDF")

    def test_pptx_to_txt_keeps_the_bullets(self) -> None:
        result = convert_file(pptx_bytes(), "deck.pptx", "txt")
        assert "خط اول" in result.data.decode("utf-8")

    def test_pptx_to_docx(self) -> None:
        result = convert_file(pptx_bytes(), "deck.pptx", "docx")
        assert result.filename.endswith(".docx")

    def test_text_to_xlsx_and_back(self) -> None:
        workbook = convert_file("نام,نمره\nعلی,20".encode(), "table.txt", "xlsx")
        assert detect_file_type(workbook.data) == "xlsx"
        back = convert_file(workbook.data, workbook.filename, "txt")
        assert "علی" in back.data.decode("utf-8")

    def test_text_to_pptx_and_back(self) -> None:
        deck = convert_file("خط اول\nخط دوم".encode(), "notes.txt", "pptx")
        assert detect_file_type(deck.data) == "pptx"
        back = convert_file(deck.data, deck.filename, "txt")
        assert "خط اول" in back.data.decode("utf-8")

    def test_pdf_to_jpg(self) -> None:
        result = convert_file(make_pdf(), "doc.pdf", "jpg")
        assert result.data[:2] == b"\xff\xd8" or result.filename.endswith(".zip")

    def test_a_pdf_cannot_become_an_image_free_text_target(self) -> None:
        with pytest.raises(FileToolError):
            convert_file(make_pdf(), "doc.pdf", "mp3")


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg is not installed on this machine")
class TestAudioConversion:
    """MP3 / OGG / WAV transcoding through the system ffmpeg."""

    def test_wav_to_mp3(self) -> None:
        result = converters.convert_audio(wav_bytes(), "voice.wav", "mp3")
        assert result.filename.endswith(".mp3")
        assert result.data

    def test_wav_to_ogg(self) -> None:
        result = converters.convert_audio(wav_bytes(), "voice.wav", "ogg")
        assert result.filename.endswith(".ogg")

    def test_convert_file_dispatches_audio(self) -> None:
        result = convert_file(wav_bytes(), "voice.wav", "mp3")
        assert result.data

    def test_an_unknown_audio_target_is_refused(self) -> None:
        with pytest.raises(FileToolError):
            converters.convert_audio(wav_bytes(), "voice.wav", "flac")

    def test_a_missing_ffmpeg_answers_in_persian(self, monkeypatch) -> None:
        monkeypatch.setattr(converters, "ffmpeg_path", lambda: None)
        with pytest.raises(FileToolError) as err:
            converters.convert_audio(wav_bytes(), "voice.wav", "mp3")
        assert "ffmpeg" in str(err.value)


class TestCorruptAndRepair:
    """The corruptor breaks what the repairer is expected to rebuild."""

    def test_a_corrupted_pdf_no_longer_opens(self) -> None:
        from pypdf import PdfReader

        broken = corrupt_file(make_pdf(), "doc.pdf")
        assert broken.filename == "corrupted_doc.pdf"
        assert len(broken.data) == len(make_pdf()), "the size must stay identical"
        with pytest.raises(Exception):  # noqa: B017 - any reader failure is a pass
            PdfReader(io.BytesIO(broken.data), strict=True)

    def test_the_repairer_rebuilds_the_pdf(self) -> None:
        from pypdf import PdfReader

        broken = corrupt_file(make_pdf(), "doc.pdf")
        fixed = repair_file(broken.data, "doc.pdf")
        assert fixed.filename == "repaired_doc.pdf"
        assert len(PdfReader(io.BytesIO(fixed.data)).pages) == 1

    def test_a_corrupted_zip_no_longer_lists(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.txt", "hello world")
            archive.writestr("b.txt", "second file")
        broken = corrupt_file(buffer.getvalue(), "arch.zip")
        with pytest.raises(zipfile.BadZipFile):
            zipfile.ZipFile(io.BytesIO(broken.data)).namelist()

    def test_the_repairer_recovers_the_surviving_entries(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.txt", "hello world")
            archive.writestr("b.txt", "second file")
        broken = corrupt_file(buffer.getvalue(), "arch.zip")
        fixed = repair_file(broken.data, "arch.zip")
        with zipfile.ZipFile(io.BytesIO(fixed.data)) as archive:
            assert "b.txt" in archive.namelist()
            assert archive.read("b.txt") == b"second file"

    def test_a_tiny_payload_is_refused(self) -> None:
        with pytest.raises(FileToolError):
            corrupt_file(b"tiny", "x.pdf")

    def test_an_unsupported_type_says_so(self) -> None:
        with pytest.raises(FileToolError) as err:
            repair_file(b"\x00\x01\x02\x03" * 8, "mystery.bin")
        assert "PDF" in str(err.value)

    def test_garbage_data_is_refused(self) -> None:
        with pytest.raises(FileToolError):
            corrupt_file(b"\x00" * 4, "x.bin")

    def test_the_tools_are_reachable_from_the_dispatcher(self) -> None:
        from apps.files.tools import run_file_action

        broken = run_file_action("corrupt", make_pdf(), "doc.pdf")
        fixed = run_file_action("repair", broken.data, "doc.pdf")
        assert fixed.data


class TestExecutor:
    """Async execution with a deadline."""

    def test_a_run_comes_back_from_the_pool(self) -> None:
        result = executor.run_tool(
            lambda action, data, name="", argument="": "done",
            "extract",
            b"data",
        )
        assert result == "done"

    def test_a_stuck_tool_is_reported_not_awaited_forever(self, settings) -> None:
        settings.FILE_TOOL_TIMEOUT_SECONDS = 0.2

        def hang(action, data, filename="", argument=""):
            time.sleep(5)
            return "never"

        started = time.monotonic()
        with pytest.raises(FileToolError) as err:
            executor.run_tool(hang, "extract", b"data")
        assert time.monotonic() - started < 3
        assert "زمان اجرای" in str(err.value)

    def test_the_tool_error_reaches_the_caller(self) -> None:
        def boom(action, data, filename="", argument=""):
            raise FileToolError("ابزار شکست خورد")

        with pytest.raises(FileToolError) as err:
            executor.run_tool(boom, "extract", b"data")
        assert "ابزار شکست خورد" in str(err.value)

    def test_the_pipeline_uses_the_pool_when_the_flag_is_on(self, monkeypatch) -> None:
        from apps.files import commands

        calls: list[str] = []
        monkeypatch.setitem(commands.FEATURE_FLAGS, "FILE_TOOLS_SUITE", True)
        monkeypatch.setattr(
            commands,
            "run_file_action",
            lambda action, data, filename="", argument="": calls.append(action) or "r",
        )
        monkeypatch.setattr(
            executor, "run_tool", lambda tool, *a, **kw: calls.append("pool") or "pooled"
        )
        assert commands._run_tool("extract", b"x", "a.txt", "") == "pooled"
        assert calls == ["pool"]

    def test_the_flag_off_keeps_the_in_thread_call(self, monkeypatch) -> None:
        from apps.files import commands

        monkeypatch.setitem(commands.FEATURE_FLAGS, "FILE_TOOLS_SUITE", False)
        marker = object()
        monkeypatch.setattr(commands, "run_file_action", lambda *a, **kw: marker)
        assert commands._run_tool("extract", b"x", "a.txt", "") is marker


class TestWiring:
    """Menus, help, hints and the picker know the new tools and formats."""

    def test_the_special_tools_have_menu_buttons(self) -> None:
        from apps.bridge.keyboards import files_ikb
        from apps.files.commands import MENU_LABELS

        labels = {button.get("text") for row in files_ikb()["inline_keyboard"] for button in row}
        assert "🔥 خراب‌کردن فایل" in labels
        assert "🩹 ترمیم فایل" in labels
        assert MENU_LABELS["🔥 خراب‌کردن فایل"] == "corrupt"
        assert MENU_LABELS["🩹 ترمیم فایل"] == "repair"

    def test_the_flag_off_hides_the_special_row(self, monkeypatch) -> None:
        from apps.bridge import keyboards

        monkeypatch.setitem(keyboards.FEATURE_FLAGS, "FILE_TOOLS_SUITE", False)
        labels = {
            button.get("text") for row in keyboards.files_ikb()["inline_keyboard"] for button in row
        }
        assert "🔥 خراب‌کردن فایل" not in labels

    def test_the_tools_are_commands(self) -> None:
        from apps.files.commands import FILE_ACTIONS, resolve_action

        assert {"corrupt", "repair"} <= FILE_ACTIONS
        assert resolve_action("/corrupt") == ("corrupt", "")
        assert resolve_action("🩹 ترمیم فایل") == ("repair", "")

    def test_the_special_tools_have_help_and_hints(self) -> None:
        from apps.files.commands import _file_hint
        from apps.files.tools import ACTION_HELP

        assert "خراب" in ACTION_HELP["corrupt"]
        assert "ترمیم" in ACTION_HELP["repair"]
        assert "خراب" in _file_hint("corrupt")
        assert "ترمیم" in _file_hint("repair")

    def test_the_file_screen_mentions_the_special_tools(self, monkeypatch) -> None:
        from apps.bridge import nav

        text = nav.screen_text(nav.K.FILES)
        assert "🩹" in text
        monkeypatch.setitem(nav.FEATURE_FLAGS, "FILE_TOOLS_SUITE", False)
        assert "🩹" not in nav.screen_text(nav.K.FILES)

    def test_the_picker_offers_the_new_combinations(self) -> None:
        from apps.files.keyboards import convert_targets_for

        assert "jpg" in convert_targets_for("pdf")
        assert {"jpg", "webp"} <= set(convert_targets_for("img"))
        assert {"txt", "csv", "pdf"} <= set(convert_targets_for("xlsx"))
        assert {"txt", "pdf"} <= set(convert_targets_for("pptx"))
        assert {"mp3", "ogg", "wav"} <= set(convert_targets_for("audio"))
        assert {"xlsx", "pptx"} <= set(convert_targets_for("txt"))


class TestFileThrottle:
    """The tool pipeline honours the per-user window."""

    def test_a_throttled_user_gets_the_notice_and_no_run(
        self, settings, stub_connector, monkeypatch
    ) -> None:
        from apps.core import ratelimit
        from apps.files import commands

        settings.FILE_RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_MIN = 1000
        settings.RATE_LIMIT_PER_HOUR = 1000
        handler, _out = make_handler()
        ran: list[str] = []
        monkeypatch.setattr(commands, "run_file_action", lambda *a, **kw: ran.append(a[0]) or None)
        first = commands._throttle_text_action(handler, "1", "4242")
        second = commands._throttle_text_action(handler, "1", "4242")
        assert first is False
        assert second is True
        assert ran == []
        assert ratelimit.NOTICE in OUTBOX

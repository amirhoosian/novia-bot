"""Format conversion beyond the plain-text path (flag ``FILE_TOOLS_SUITE``).

Three families the text converter cannot handle on its own:

**Images** — PNG / JPG / WEBP re-encoding through Pillow (the source may be
any format Pillow opens, including HEIC via ``pillow-heif``).

**Office** — XLSX and PPTX read **and** write through ``openpyxl`` /
``python-pptx`` (justified new dependencies: hand-rolled OOXML would be far
more fragile than the canonical libraries).

**Audio** — MP3 / OGG / WAV transcoding through the system ``ffmpeg``
binary; when it is missing the tool answers with a clear Persian message
instead of failing halfway.

Everything here is synchronous and thread-safe (no ORM, no global state), so
it can run inside :mod:`apps.files.executor`'s worker pool.
"""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from .services import FileResult, FileToolError, open_image

logger = logging.getLogger(__name__)

#: Image formats the converter can *produce*.
IMAGE_TARGETS = ("png", "jpg", "webp")

#: Audio formats the converter can *produce* (through ``ffmpeg``).
AUDIO_TARGETS = ("mp3", "ogg", "wav")

#: Detected type → mime type, for the results produced here.
MIME_BY_TARGET = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
}

#: ``ffmpeg`` codec flags per audio target.
_AUDIO_CODEC: dict[str, list[str]] = {
    "mp3": ["-codec:a", "libmp3lame", "-q:a", "4"],
    "ogg": ["-codec:a", "libvorbis", "-q:a", "5"],
    "wav": ["-codec:a", "pcm_s16le"],
}

#: Extension the source file is written with so ``ffmpeg`` can sniff it.
_SOURCE_EXT: dict[str, str] = {"mp3": "mp3", "ogg": "ogg", "wav": "wav"}


def ffmpeg_path() -> str | None:
    """Return the ``ffmpeg`` binary path, or ``None`` when it is not installed.

    Returns:
        Absolute path of the executable, or ``None``.
    """
    return shutil.which("ffmpeg")


def convert_image(data: bytes, filename: str = "", target: str = "") -> FileResult:
    """Re-encode an image into ``png`` / ``jpg`` / ``webp``.

    Args:
        data: Source image bytes (any format Pillow opens, HEIC included).
        filename: Original file name (its stem names the result).
        target: ``png``, ``jpg`` or ``webp``.

    Returns:
        A :class:`~apps.files.services.FileResult` with the new image bytes.

    Raises:
        FileToolError: Unknown target, unreadable image or a failed save.
    """
    kind = (target or "").strip().lower()
    if kind == "jpeg":
        kind = "jpg"
    if kind not in IMAGE_TARGETS:
        raise FileToolError(f"فرمت مقصد عکس پشتیبانی نمی‌شود. گزینه‌ها: {', '.join(IMAGE_TARGETS)}")
    image = open_image(data)
    stem = Path(filename or "image").stem or "image"
    # JPEG has no alpha channel: composite on white instead of crashing.
    if kind == "jpg" and image.mode in {"RGBA", "LA", "P"}:
        from PIL import Image

        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.split()[-1])
        image = background
    elif image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    # Pillow uses 'JPEG' as the format name; 'JPG' is not recognised.
    pillow_format = "JPEG" if kind == "jpg" else kind.upper()
    buffer = io.BytesIO()
    try:
        image.save(buffer, format=pillow_format)
    except Exception as exc:  # pragma: no cover - Pillow rarely fails here
        raise FileToolError(f"ذخیره عکس ممکن نشد: {exc}") from exc
    return FileResult(
        data=buffer.getvalue(),
        filename=f"{stem}.{kind}",
        mime_type=MIME_BY_TARGET[kind],
        summary=f"🖼️ عکس به {kind.upper()} تبدیل شد.",
        stats={"width": int(image.width), "height": int(image.height)},
    )


def convert_audio(data: bytes, filename: str = "", target: str = "") -> FileResult:
    """Transcode an audio file between ``mp3`` / ``ogg`` / ``wav``.

    Args:
        data: Source audio bytes (mp3, ogg or wav).
        filename: Original file name (its stem names the result).
        target: Destination audio format.

    Returns:
        A :class:`~apps.files.services.FileResult` with the transcoded bytes.

    Raises:
        FileToolError: Unknown target, missing ``ffmpeg`` or a failed run.
    """
    kind = (target or "").strip().lower()
    if kind not in AUDIO_TARGETS:
        raise FileToolError(
            f"فرمت مقصد صوتی پشتیبانی نمی‌شود. گزینه‌ها: {', '.join(AUDIO_TARGETS)}"
        )
    binary = ffmpeg_path()
    if not binary:
        raise FileToolError(
            "ابزار ffmpeg روی سرور نصب نیست؛ تبدیل فایل صوتی ممکن نیست. "
            "(نصب: apt install ffmpeg)"
        )
    source_ext = _SOURCE_EXT.get(_source_ext_of(filename, data), "bin")
    stem = Path(filename or "audio").stem or "audio"
    with tempfile.TemporaryDirectory(prefix="novia-audio-") as tmp:
        source = Path(tmp) / f"source.{source_ext}"
        destination = Path(tmp) / f"converted.{kind}"
        source.write_bytes(data)
        command = [
            binary,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            *_AUDIO_CODEC[kind],
            str(destination),
        ]
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                command,
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FileToolError(f"اجرای ffmpeg ممکن نشد: {exc}") from exc
        if completed.returncode != 0 or not destination.exists():
            detail = (completed.stderr or b"").decode("utf-8", "replace").strip()[:300]
            raise FileToolError(f"تبدیل فایل صوتی ناموفق بود: {detail or 'خطای ناشناخته'}")
        payload = destination.read_bytes()
    if not payload:  # pragma: no cover - ffmpeg wrote an empty file
        raise FileToolError("تبدیل فایل صوتی فایل خروجی ساخت.")
    return FileResult(
        data=payload,
        filename=f"{stem}.{kind}",
        mime_type=MIME_BY_TARGET[kind],
        summary=f"🎵 فایل صوتی به {kind.upper()} تبدیل شد.",
        stats={"bytes": len(payload)},
    )


def _source_ext_of(filename: str, data: bytes) -> str:
    """Guess the source audio extension (name first, then magic bytes).

    Args:
        filename: Original file name.
        data: Source bytes.

    Returns:
        ``mp3`` / ``ogg`` / ``wav`` (default ``mp3``).
    """
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    if suffix in _SOURCE_EXT:
        return suffix
    if data[:4] == b"RIFF":
        return "wav"
    if data[:4] == b"OggS":
        return "ogg"
    return "mp3"


def read_xlsx_rows(data: bytes) -> list[list[str]]:
    """Read every cell of an ``.xlsx`` workbook as strings.

    Args:
        data: Raw XLSX bytes.

    Returns:
        A list of rows (each a list of cell strings), sheet by sheet.

    Raises:
        FileToolError: ``openpyxl`` is missing or the workbook cannot be read.
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه openpyxl نصب نیست.") from exc
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise FileToolError(f"خواندن فایل Excel ممکن نشد: {exc}") from exc
    rows: list[list[str]] = []
    try:
        for sheet in workbook.worksheets:
            rows.append([f"— {sheet.title} —"])
            for row in sheet.iter_rows(values_only=True):
                rows.append(["" if cell is None else str(cell) for cell in row])
    finally:
        workbook.close()
    return rows


def rows_to_text(rows: list[list[str]]) -> str:
    """Flatten workbook rows into tab-separated text.

    Args:
        rows: Rows as returned by :func:`read_xlsx_rows`.

    Returns:
        The workbook as plain text (one line per row).
    """
    return "\n".join("\t".join(cell for cell in row) for row in rows)


def rows_to_csv(rows: list[list[str]]) -> str:
    """Render workbook rows as CSV text.

    Args:
        rows: Rows as returned by :func:`read_xlsx_rows`.

    Returns:
        The workbook as CSV (the ``— sheet —`` separators are kept as lines).
    """
    import csv

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def write_xlsx(text: str) -> bytes:
    """Build an ``.xlsx`` workbook out of plain text.

    Each line becomes one row; a line split on ``,`` or a tab becomes several
    cells, so a pasted table keeps its columns.

    Args:
        text: The source text.

    Returns:
        The XLSX bytes.

    Raises:
        FileToolError: ``openpyxl`` is missing or the write fails.
    """
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه openpyxl نصب نیست.") from exc
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    for line in (text or "").splitlines():
        if "\t" in line:
            cells = line.split("\t")
        elif "," in line:
            cells = [part.strip() for part in line.split(",")]
        else:
            cells = [line]
        sheet.append(cells[:200])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def pptx_to_text(data: bytes) -> str:
    """Extract the text of every slide of a ``.pptx`` deck.

    Args:
        data: Raw PPTX bytes.

    Returns:
        The deck text, slide by slide.

    Raises:
        FileToolError: ``python-pptx`` is missing or the deck cannot be read.
    """
    try:
        from pptx import Presentation
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه python-pptx نصب نیست.") from exc
    try:
        presentation = Presentation(io.BytesIO(data))
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PowerPoint ممکن نشد: {exc}") from exc
    lines: list[str] = []
    for number, slide in enumerate(presentation.slides, start=1):
        lines.append(f"— اسلاید {number} —")
        for shape in slide.shapes:
            text_frame = getattr(shape, "text_frame", None)
            if text_frame is None:
                continue
            for paragraph in text_frame.paragraphs:
                content = "".join(run.text for run in paragraph.runs).strip()
                if content:
                    lines.append(content)
    return "\n".join(lines)


def write_pptx(text: str) -> bytes:
    """Build a ``.pptx`` deck out of plain text.

    Every non-empty paragraph becomes its own bullet on a single title slide,
    capped so one huge text cannot build a 400-slide deck.

    Args:
        text: The source text.

    Returns:
        The PPTX bytes.

    Raises:
        FileToolError: ``python-pptx`` is missing or the write fails.
    """
    try:
        from pptx import Presentation
        from pptx.util import Inches
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه python-pptx نصب نیست.") from exc
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.6), Inches(0.6), Inches(8.8), Inches(6.8))
    frame = box.text_frame
    frame.word_wrap = True
    paragraphs = [line.strip() for line in (text or "").splitlines() if line.strip()][:200]
    if not paragraphs:
        paragraphs = ["(متنی برای تبدیل وجود ندارد)"]
    frame.text = paragraphs[0]
    for line in paragraphs[1:]:
        paragraph = frame.add_paragraph()
        paragraph.text = line
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def pdf_to_jpg(data: bytes, filename: str = "") -> FileResult:
    """Render every page of a PDF into JPEG files.

    A single page comes back as one ``.jpg``; a longer document is packed
    into a ZIP archive, exactly like :func:`~apps.files.services.pdf_to_png`
    does for PNG.

    Args:
        data: Raw PDF bytes.
        filename: Source file name (its stem names the results).

    Returns:
        A :class:`~apps.files.services.FileResult` with the image bytes.

    Raises:
        FileToolError: When ``pypdfium2`` is missing or the PDF unreadable.
    """
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdfium2 نصب نیست.") from exc
    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PDF ممکن نشد: {exc}") from exc
    pages: list[bytes] = []
    try:
        for index in range(len(document)):
            image = document[index].render(scale=2.0).to_pil()
            try:
                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, format="JPEG", quality=90)
                pages.append(buffer.getvalue())
            finally:
                image.close()
    except Exception as exc:
        raise FileToolError(f"تبدیل صفحات PDF به JPG ممکن نشد: {exc}") from exc
    finally:
        try:
            document.close()
        except Exception:  # pragma: no cover - pdfium tolerates a double close
            pass
    if not pages:
        raise FileToolError("فایل PDF هیچ صفحه‌ای ندارد.")
    stem = Path(filename or "document").stem or "document"
    if len(pages) == 1:
        return FileResult(
            data=pages[0],
            filename=f"{stem}.jpg",
            mime_type="image/jpeg",
            summary="🖼️ صفحه PDF به JPG تبدیل شد.",
            stats={"pages": 1},
        )
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, page in enumerate(pages, start=1):
            archive.writestr(f"{stem}-{number}.jpg", page)
    return FileResult(
        data=buffer.getvalue(),
        filename=f"{stem}.zip",
        mime_type="application/zip",
        summary=f"🖼️ {len(pages)} صفحه PDF به JPG تبدیل شد (فایل ZIP).",
        stats={"pages": len(pages)},
    )

"""Offline file tools — **no AI and no network required**.

Every function is a pure local transformation. Optional third-party
dependencies (pypdf, python-docx, reportlab, pillow, pytesseract, pikepdf) are
imported lazily and reported through :class:`FileToolError` when missing.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .limits import SPECIAL_FILE_MAX_BYTES, STANDARD_FILE_MAX_BYTES, effective_max_file_bytes
from .vision import is_configured, should_try, transcribe_image

logger = logging.getLogger(__name__)


class FileToolError(Exception):
    """Raised when a file operation fails (bad input or missing dependency)."""


#: Standard upload ceiling (100 MiB). Elevated Special Users may reach 1 GiB.
MAX_FILE_SIZE = STANDARD_FILE_MAX_BYTES


def uploads_dir() -> Path:
    """Directory where downloads are parked until the cleanup removes them.

    ``MEDIA_ROOT/uploads`` when ``MEDIA_ROOT`` is configured, ``media/uploads``
    under the project root otherwise — Django's own default for ``MEDIA_ROOT``
    is an empty string, which would resolve against the current directory.

    Returns:
        The directory, created when it did not exist yet.
    """
    from django.conf import settings

    root = str(getattr(settings, "MEDIA_ROOT", "") or "").strip()
    base = Path(root) if root else Path(settings.BASE_DIR) / "media"
    path = base / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


#: Friendly Persian labels for file sizes.
_UNITS = ("بایت", "کیلوبایت", "مگابایت", "گیگابایت")


def human_size(num_bytes: int) -> str:
    """Render a byte count with a Persian unit.

    Args:
        num_bytes: The size in bytes.

    Returns:
        A short human-readable string, e.g. ``۲۰ مگابایت``.
    """
    value = float(num_bytes)
    for unit in _UNITS:
        if value < 1024 or unit == _UNITS[-1]:
            rendered = f"{value:.0f}" if value >= 10 or value.is_integer() else f"{value:.1f}"
            return f"{rendered} {unit}"
        value /= 1024
    return f"{num_bytes} بایت"  # pragma: no cover - unreachable

def check_size(
    data: bytes,
    max_size: int | None = None,
    user_id: str | None = None,
    platform: str | None = None,
) -> int:
    """Validate a file's size before any processing happens.

    Args:
        data: Raw file bytes.
        max_size: Optional explicit ceiling. When omitted (or when ``user_id``
            is supplied), the effective ceiling is resolved from elevated
            Special User file access vs the standard 100 MiB limit.
        user_id: Platform user id (optional; enables elevated-limit lookup).
        platform: Platform name (optional).

    Returns:
        The file size in bytes.

    Raises:
        FileToolError: When the file is empty or larger than the effective max.
    """
    if user_id:
        effective_max_size = effective_max_file_bytes(user_id=user_id, platform=platform)
    elif max_size is not None:
        effective_max_size = max_size
    else:
        effective_max_size = MAX_FILE_SIZE
    size = len(data)
    if size == 0:
        raise FileToolError("فایل خالی است.")
    if size > effective_max_size:
        raise FileToolError(
            f"حجم فایل بیش از حد مجاز است "
            f"({human_size(size)} > {human_size(effective_max_size)}).\n"
            f"حداکثر اندازه استاندارد: {human_size(STANDARD_FILE_MAX_BYTES)}\n"
            f"حداکثر اندازه ویژه: {human_size(SPECIAL_FILE_MAX_BYTES)}"
        )
    return size


@dataclass
class FileResult:
    """Outcome of one offline file operation.

    Attributes:
        text: Text result (extraction, transformed text, report).
        data: Binary result (converted/compressed/split file), if any.
        filename: Suggested file name for ``data``.
        mime_type: Mime type of ``data``.
        summary: Short Persian summary for the chat message.
    """

    text: str = ""
    data: bytes | None = None
    filename: str = ""
    mime_type: str = ""
    summary: str = ""
    stats: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Text tools (pure standard library)
# ---------------------------------------------------------------------------


def word_count(text: str) -> dict[str, int]:
    """Count words, characters and lines in a text.

    Args:
        text: The text to measure.

    Returns:
        Mapping with ``words``, ``characters``, ``lines`` and ``sentences``.
    """
    words = len(text.split())
    sentences = len([s for s in re.split(r"[.!?؟\n]+", text) if s.strip()])
    return {
        "words": words,
        "characters": len(text),
        "characters_no_spaces": len(re.sub(r"\s", "", text)),
        "lines": len(text.splitlines()) or (1 if text else 0),
        "sentences": sentences,
    }


def to_upper(text: str) -> str:
    """Upper-case every letter (Persian letters are unaffected)."""
    return text.upper()


def to_lower(text: str) -> str:
    """Lower-case every letter."""
    return text.lower()


def trim_spaces(text: str) -> str:
    """Collapse repeated whitespace and strip each line."""
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines)


def count_chars(text: str, needle: str = "") -> dict[str, int]:
    """Count occurrences of ``needle`` (or characters when empty)."""
    if not needle:
        return {"characters": len(text), "occurrences": 0}
    return {"characters": len(text), "occurrences": text.count(needle)}


def dedupe_lines(text: str) -> tuple[str, int]:
    """Remove duplicate lines, keeping the first occurrence.

    Returns:
        ``(clean_text, removed_count)``.
    """
    seen: set[str] = set()
    kept: list[str] = []
    removed = 0
    for line in text.splitlines():
        key = line.strip()
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        kept.append(line)
    return "\n".join(kept), removed


# ---------------------------------------------------------------------------
# PDF / Word tools
# ---------------------------------------------------------------------------


def extract_pdf(data: bytes) -> FileResult:
    """Extract text from a PDF using ``pypdf``.

    Args:
        data: Raw PDF bytes.

    Returns:
        A :class:`FileResult` with the extracted text.

    Raises:
        FileToolError: If ``pypdf`` is missing or the PDF cannot be read.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست (pip install pypdf).") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PDF ممکن نشد: {exc}") from exc
    text = "\n\n".join(pages).strip()
    return FileResult(
        text=text,
        summary=f"📄 متن استخراج شد — {len(reader.pages)} صفحه، {len(text.split())} کلمه",
        stats={"pages": len(reader.pages), "words": len(text.split())},
    )


def extract_docx(data: bytes) -> FileResult:
    """Extract text from a Word document using ``python-docx``."""
    try:
        import docx  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه python-docx نصب نیست.") from exc
    try:
        document = docx.Document(io.BytesIO(data))
        text = "\n".join(p.text for p in document.paragraphs).strip()
    except Exception as exc:
        raise FileToolError(f"خواندن فایل Word ممکن نشد: {exc}") from exc
    return FileResult(
        text=text,
        summary=f"📄 متن فایل Word استخراج شد — {len(text.split())} کلمه",
        stats={"paragraphs": len(document.paragraphs), "words": len(text.split())},
    )


def extract_text(data: bytes, filename: str = "") -> str:
    """Extract text from PDF, Word, Excel, PowerPoint or plain text.

    Args:
        data: Raw file bytes.
        filename: Original file name (used to detect the type).

    Returns:
        The extracted text.

    Raises:
        FileToolError: If the type is unsupported or extraction fails.
    """
    name = (filename or "").lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return extract_pdf(data).text
    if data[:2] == b"PK" or name.endswith((".docx", ".xlsx", ".pptx")):
        kind = _zip_kind_for(data) or "docx"
        if kind == "xlsx":
            from .converters import read_xlsx_rows, rows_to_text

            return rows_to_text(read_xlsx_rows(data))
        if kind == "pptx":
            from .converters import pptx_to_text

            return pptx_to_text(data)
        return extract_docx(data).text
    if name.endswith((".txt", ".md", ".csv", ".json")):
        decoded = _decode_text(data)
        if decoded is not None:
            return decoded
    # The download path of a platform often carries no extension at all
    # (``documents/file_123``), so the bytes are the only clue left.
    decoded = _decode_text(data)
    if decoded is not None:
        return decoded
    raise FileToolError("این نوع فایل پشتیبانی نمی‌شود. (PDF، Word، Excel، PowerPoint یا TXT)")


#: Tried in order when decoding unknown payloads as text.
_TEXT_ENCODINGS = ("utf-8", "utf-8-sig", "cp1256", "latin-1")


def _control_ratio(text: str) -> float:
    """Share of control characters (tabs and newlines excluded)."""
    if not text:
        return 1.0
    control = sum(1 for ch in text if (ord(ch) < 32 and ch not in "\t\n\r") or ch == "\x7f")
    return control / len(text)


def _decode_text(data: bytes) -> str | None:
    """Decode bytes that look like plain text, or return ``None``.

    Used when the platform lost the file name: a UTF-8 (or Windows-1256)
    payload with no NUL bytes and almost no control characters is text.

    Args:
        data: Raw file bytes.

    Returns:
        The decoded text, or ``None`` when the payload is binary.
    """
    if not data:
        return None
    if b"\x00" in data[:4096]:
        # Binaries (and UTF-16 text, which we do not accept) carry NUL bytes.
        return None
    for encoding in _TEXT_ENCODINGS:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        # latin-1 always succeeds, so the control ratio is what rejects binaries.
        if _control_ratio(text) > 0.02:
            return None
        return text
    return None


# ---------------------------------------------------------------------------
# Magic-byte type detection (bytes beat extensions) + small derived caches
# ---------------------------------------------------------------------------

#: Image types Pillow can open (HEIC/HEIF included — ``open_image`` registers
#: the pillow-heif plugin on demand).
IMAGE_TYPES = frozenset({"jpg", "jpeg", "png", "webp", "gif", "bmp", "heic", "heif", "tif", "tiff"})

#: Audio types the converter can transcode (see :mod:`apps.files.converters`).
AUDIO_TYPES = frozenset({"mp3", "ogg", "wav"})

#: Extensions accepted when the bytes carry no signature at all.
SUPPORTED_EXTENSIONS = frozenset(
    {
        "pdf",
        "docx",
        "txt",
        "jpg",
        "png",
        "webp",
        "gif",
        "bmp",
        "heic",
        "xlsx",
        "pptx",
        "mp3",
        "ogg",
        "wav",
    }
)

#: Detected type → mime type, for results that keep the input's type.
_MIME_BY_TYPE = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "txt": "text/plain",
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "heic": "image/heic",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
}

#: TTL (seconds) for cheap-to-read, expensive-to-compute values: the type of a
#: payload, a PDF's page count, the OCR languages installed on this machine.
DERIVED_TTL = 3600


def _derived_get(key: str):
    """Read a derived value from Django's cache.

    Args:
        key: Cache key.

    Returns:
        The cached value, or ``None`` on a miss (or when no backend answers).
    """
    try:
        from django.core.cache import cache

        return cache.get(key)
    except Exception:  # pragma: no cover - a cache backend must never fail a run
        return None


def _derived_set(key: str, value: object) -> None:
    """Write a derived value to Django's cache (best effort).

    Args:
        key: Cache key.
        value: Value to remember for :data:`DERIVED_TTL` seconds.
    """
    try:
        from django.core.cache import cache

        cache.set(key, value, DERIVED_TTL)
    except Exception:  # pragma: no cover - a cache backend must never fail a run
        pass


def _head_bytes(source: bytes | bytearray | str | Path, size: int) -> tuple[bytes, str]:
    """Return the first ``size`` bytes of a payload plus its file name.

    Args:
        source: Raw bytes, or a path to read them from.
        size: How many bytes to take.

    Returns:
        ``(head, name)`` — ``name`` is empty when ``source`` was already bytes.
    """
    if isinstance(source, (bytes, bytearray)):
        return bytes(source[:size]), ""
    path = Path(source)
    try:
        with path.open("rb") as handle:
            return handle.read(size), path.name
    except OSError:  # pragma: no cover - an unreadable path is simply unknown
        return b"", path.name


def _sniff_magic(head: bytes) -> str | None:
    """Classify a payload from its leading bytes, or ``None`` when unknown.

    Args:
        head: First bytes of the payload (a few kilobytes at most).

    Returns:
        A type id such as ``"pdf"`` / ``"jpg"``, or ``None`` when no known
        signature matched (plain text has no magic number).
    """
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "docx"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if head.startswith(b"OggS"):
        return "ogg"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    # ISO base media (HEIC/HEIF/AVIF): a ftyp box whose brand names the family.
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand[:4] in {b"heic", b"heix", b"heif", b"mif1", b"msf1", b"heim"}:
            return "heic"
        if brand[:3] == b"avi":
            return "heic"
    if head.startswith(b"GIF8"):
        return "gif"
    if head.startswith(b"BM"):
        return "bmp"
    return None


#: OOXML/ODF containers are all zips: the entries tell them apart.
_ZIP_MARKERS: tuple[tuple[str, str], ...] = (
    ("word/document.xml", "docx"),
    ("xl/workbook.xml", "xlsx"),
    ("ppt/presentation.xml", "pptx"),
    ("content.xml", "odt"),
)


def _zip_kind(handle: object) -> str | None:
    """Classify a zip payload by the entries it carries.

    Args:
        handle: An open, seekable binary file object (path or ``BytesIO``).

    Returns:
        ``docx`` / ``xlsx`` / ``pptx`` / ``zip``, or ``None`` when the
        archive cannot be opened at all (the caller then keeps the historical
        ``docx`` answer instead of failing).
    """
    import zipfile

    try:
        with zipfile.ZipFile(handle) as archive:  # type: ignore[call-overload]
            names = set(archive.namelist())
    except Exception:
        return None
    for marker, kind in _ZIP_MARKERS:
        if marker in names:
            return kind
    if any(name.startswith("xl/") for name in names):
        return "xlsx"
    if any(name.startswith("ppt/") for name in names):
        return "pptx"
    return "zip"


def _zip_kind_for(source: bytes | bytearray | str | Path) -> str | None:
    """Classify a zip payload from bytes or a path (``None`` when unreadable).

    Args:
        source: Raw bytes, or a path to the file.

    Returns:
        ``docx`` / ``xlsx`` / ``pptx`` / ``zip``, or ``None``.
    """
    try:
        if isinstance(source, (bytes, bytearray)):
            return _zip_kind(io.BytesIO(bytes(source)))
        with open(source, "rb") as handle:  # noqa: PTH123 - Path.open avoids the same dance
            return _zip_kind(handle)
    except Exception:
        return None


def require_pdf(data: bytes, filename: str = "", *, action: str = "") -> str:
    """Guard every PDF-only tool against a non-PDF payload.

    Feeding a JPEG/PNG to ``pypdf``/``pdfium`` produces opaque parser errors
    («Stream has ended unexpectedly», «unable to find trailer dictionary»)
    that tell the user nothing. The type is therefore resolved from the
    **bytes** (not the extension) before any parser runs, and a friendly
    Persian answer is produced instead.

    Args:
        data: Raw source bytes.
        filename: Source file name.
        action: Human name of the tool, used in the error message.

    Returns:
        The detected type (always ``"pdf"`` on success).

    Raises:
        FileToolError: When the payload is not a PDF. An image gets the
            user-friendly retry wording from the product spec; anything else
            is told which tool accepts which type.
    """
    kind = detect_file_type(data, filename)
    if kind == "pdf":
        return kind

    label = action or "این ابزار"
    if kind in IMAGE_TYPES:
        raise FileToolError(
            "⚠️ مشکلی در دریافت یا پردازش فایل تصویر پیش آمد. لطفاً دوباره تلاش کنید."
        )
    raise FileToolError(f"{label} فقط برای فایل PDF است (فایل ارسالی: {kind or 'نامشخص'}).")


def detect_file_type(source: bytes | bytearray | str | Path, filename: str = "") -> str:
    """Detect what a file really is — from its bytes, not its name.

    Signature first (``%PDF``, ``PK\\x03\\x04``, JPEG/PNG/WEBP/GIF/BMP markers),
    then a plain-text heuristic, and only as a last resort the extension: a
    ``.pdf`` that is really a JPG must open as a JPG.

    Args:
        source: Raw bytes, or a path to read the bytes from.
        filename: Original file name (used only when the bytes say nothing).

    Returns:
        ``"pdf"``, ``"docx"``, ``"txt"``, an image type, or ``"unknown"``.
    """
    head, derived = _head_bytes(source, 4096)
    name = filename or derived
    if not head:
        return "unknown"
    magic = _sniff_magic(head)
    if magic == "docx":
        # Every OOXML file is a zip: open it and see what it really holds.
        magic = _zip_kind_for(source) or "docx"
    if magic is not None:
        key = "files:type:" + hashlib.sha256(head[:64]).hexdigest()
        cached = _derived_get(key)
        if cached is None:
            _derived_set(key, magic)
            return magic
        return str(cached)
    # No signature: only a payload that decodes as text with almost no
    # control characters counts as text; the extension is the last resort.
    text = _decode_text(head)
    if text is not None and _control_ratio(text) <= 0.02:
        return "txt"
    extension = Path(name or "").suffix.lower().lstrip(".")
    if extension == "jpeg":
        return "jpg"
    if extension in {"md", "csv", "json"}:
        return "txt"
    return extension if extension in SUPPORTED_EXTENSIONS else "unknown"


def file_group(kind: str) -> str:
    """Fold a detected type into the group the ``/convert`` picker knows.

    Args:
        kind: Result of :func:`detect_file_type`.

    Returns:
        ``"pdf"``, ``"docx"``, ``"xlsx"``, ``"pptx"``, ``"txt"``, ``"img"``,
        ``"audio"`` or ``"unknown"``.
    """
    if kind in IMAGE_TYPES:
        return "img"
    if kind in AUDIO_TYPES:
        return "audio"
    if kind in {"pdf", "docx", "txt", "xlsx", "pptx"}:
        return kind
    return "unknown"


def file_type_label(kind: str) -> str:
    """Persian/ASCII label shown to the user for a detected type.

    Args:
        kind: Result of :func:`detect_file_type`.

    Returns:
        A short human label such as ``PDF`` or ``عکس JPG``.
    """
    labels = {
        "pdf": "PDF",
        "docx": "Word",
        "xlsx": "Excel",
        "pptx": "PowerPoint",
        "txt": "متن ساده",
        "jpg": "عکس JPG",
        "png": "عکس PNG",
        "webp": "عکس WEBP",
        "gif": "عکس GIF",
        "bmp": "عکس BMP",
        "heic": "عکس HEIC",
        "mp3": "صدای MP3",
        "ogg": "صدای OGG",
        "wav": "صدای WAV",
    }
    return labels.get(kind, "نامشخص")


def cleanup_temp_file(path: str | Path | None) -> bool:
    """Delete one temporary file, swallowing (but logging) every failure.

    Called from ``finally`` blocks after the upload: whatever happened to the
    run — success, tool error, upload error — the bytes leave the disk.

    Args:
        path: File to remove (``None``/empty is a no-op).

    Returns:
        ``True`` when the file was removed (or was already gone).
    """
    if not path:
        return False
    target = Path(path)
    try:
        if target.is_file():
            target.unlink()
        return True
    except OSError as exc:
        logger.warning("Failed to delete %s: %s", target, exc)
        return False


def compress_text(text: str) -> bytes:
    """Compress a text with zlib so it can be sent back as a file."""
    return zlib.compress(text.encode("utf-8"), 9)


# ---------------------------------------------------------------------------
# Conversion / merge / split / compress / OCR
# ---------------------------------------------------------------------------

#: Supported ``/convert`` targets (flag ``FILE_TOOLS_SUITE``): documents,
#: spreadsheets, presentations, images and audio containers.
CONVERT_TARGETS = (
    "txt",
    "pdf",
    "docx",
    "md",
    "csv",
    "xlsx",
    "pptx",
    "png",
    "jpg",
    "webp",
    "mp3",
    "ogg",
    "wav",
)


def text_to_pdf(text: str) -> bytes:
    """Render plain text into a PDF using ``reportlab``.

    Persian shaping is not handled by reportlab; text is written as-is.
    """
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه reportlab نصب نیست (pip install reportlab).") from exc
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 40
    for line in text.splitlines() or [""]:
        while y < 40:
            pdf.showPage()
            y = height - 40
        pdf.drawString(40, y, line[:110])
        y -= 16
    pdf.save()
    return buffer.getvalue()


def text_to_docx(text: str) -> bytes:
    """Render plain text into a ``.docx`` using ``python-docx``."""
    try:
        import docx  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه python-docx نصب نیست.") from exc
    document = docx.Document()
    for line in text.splitlines():
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def convert_text(text: str, target: str) -> FileResult:
    """Convert extracted text into another format (offline).

    Args:
        text: Source text.
        target: One of :data:`CONVERT_TARGETS`.

    Returns:
        A :class:`FileResult` carrying the converted bytes.

    Raises:
        FileToolError: For an unknown target.
    """
    target = (target or "").strip().lower().lstrip(".")
    if target in {"txt", "md", "csv"}:
        return FileResult(
            data=text.encode("utf-8"),
            filename=f"converted.{target}",
            mime_type="text/plain",
            summary=f"🔄 تبدیل به {target} انجام شد.",
        )
    if target == "pdf":
        return FileResult(
            data=text_to_pdf(text),
            filename="converted.pdf",
            mime_type="application/pdf",
            summary="🔄 تبدیل به PDF انجام شد.",
        )
    if target == "docx":
        return FileResult(
            data=text_to_docx(text),
            filename="converted.docx",
            mime_type=("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            summary="🔄 تبدیل به Word انجام شد.",
        )
    if target == "xlsx":
        from .converters import MIME_BY_TARGET, write_xlsx

        return FileResult(
            data=write_xlsx(text),
            filename="converted.xlsx",
            mime_type=MIME_BY_TARGET["xlsx"],
            summary="🔄 تبدیل به Excel انجام شد.",
        )
    if target == "pptx":
        from .converters import MIME_BY_TARGET, write_pptx

        return FileResult(
            data=write_pptx(text),
            filename="converted.pptx",
            mime_type=MIME_BY_TARGET["pptx"],
            summary="🔄 تبدیل به PowerPoint انجام شد.",
        )
    raise FileToolError(f"فرمت مقصد پشتیبانی نمی‌شود. گزینه‌ها: {', '.join(CONVERT_TARGETS)}")


def image_to_pdf(data: bytes, filename: str = "") -> FileResult:
    """Render one image into a single-page PDF (offline, via Pillow).

    Args:
        data: Image bytes (any format Pillow reads, incl. HEIC).
        filename: Original file name (its stem names the result).

    Returns:
        A :class:`FileResult` carrying the PDF bytes.

    Raises:
        FileToolError: When the image cannot be opened or written.
    """
    image = open_image(data)
    try:
        width, height = image.size
        if image.mode not in {"RGB", "L"}:
            image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="PDF")
        payload = buffer.getvalue()
    except Exception as exc:
        raise FileToolError(f"ساخت PDF از تصویر ممکن نشد: {exc}") from exc
    finally:
        try:
            image.close()
        except Exception:  # pragma: no cover - Pillow always tolerates close()
            pass
    stem = Path(filename or "image").stem or "image"
    return FileResult(
        data=payload,
        filename=f"{stem}.pdf",
        mime_type="application/pdf",
        summary=f"🖼️ تصویر به PDF تبدیل شد ({width}×{height} پیکسل).",
        stats={"width": width, "height": height},
    )


def pdf_page_count(data: bytes) -> int:
    """Number of pages in a PDF (cached — the parse is the expensive part).

    Args:
        data: Raw PDF bytes.

    Returns:
        Page count (``0`` when the file cannot be read).

    Raises:
        FileToolError: If ``pypdf`` is missing.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست (pip install pypdf).") from exc
    key = "files:pages:" + hashlib.sha256(data).hexdigest()
    cached = _derived_get(key)
    if cached is not None:
        return int(cached)
    try:
        pages = len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return 0
    _derived_set(key, pages)
    return pages


def pdf_to_png(data: bytes, filename: str = "", scale: float = 2.0) -> FileResult:
    """Rasterise PDF pages to PNG with ``pypdfium2`` (no system dependencies).

    One page is sent as a single PNG; several pages are zipped, because a chat
    of ten photos is unusable.

    Args:
        data: Raw PDF bytes.
        filename: Original file name (its stem names the result).
        scale: Render scale (``2.0`` ≈ 144 DPI).

    Returns:
        A :class:`FileResult` with one PNG or a ZIP of them.

    Raises:
        FileToolError: When the renderer is missing or the PDF cannot be read.
    """
    require_pdf(data, filename, action="تبدیل PDF به عکس")
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError(
            "کتابخانه pypdfium2 نصب نیست (pip install pypdfium2) تا صفحات PDF به عکس تبدیل شوند."
        ) from exc

    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PDF ممکن نشد: {exc}") from exc

    pages: list[bytes] = []
    try:
        for index in range(len(document)):
            image = document[index].render(scale=scale).to_pil()
            try:
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                pages.append(buffer.getvalue())
            finally:
                image.close()
    except Exception as exc:
        raise FileToolError(f"تبدیل صفحات PDF به PNG ممکن نشد: {exc}") from exc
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
            filename=f"{stem}.png",
            mime_type="image/png",
            summary="🖼️ صفحه PDF به PNG تبدیل شد.",
            stats={"pages": 1},
        )
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number, page in enumerate(pages, start=1):
            archive.writestr(f"{stem}-{number}.png", page)
    return FileResult(
        data=buffer.getvalue(),
        filename=f"{stem}.zip",
        mime_type="application/zip",
        summary=f"🖼️ {len(pages)} صفحه PDF به PNG تبدیل شد (فایل ZIP).",
        stats={"pages": len(pages)},
    )


def convert_file(data: bytes, filename: str = "", target: str = "") -> FileResult:
    """Convert a file to ``target``, dispatching on what the bytes really are.

    The source type comes from :func:`detect_file_type`, so a PDF renamed to
    ``.txt`` is still handled as a PDF — and an image can become a PDF or go
    through OCR instead of silently turning into garbage text. Spreadsheets,
    presentations and audio take the same route (``FILE_TOOLS_SUITE``).

    Args:
        data: Source file bytes.
        filename: Source file name.
        target: Destination format, see :data:`CONVERT_TARGETS`.

    Returns:
        A :class:`FileResult` carrying the converted bytes or text.

    Raises:
        FileToolError: For an unknown target or an impossible combination.
    """
    target = (target or "").strip().lower().lstrip(".")
    if target == "jpeg":
        target = "jpg"
    if not target:
        raise FileToolError("فرمت مقصد انتخاب نشده است.")
    if target not in CONVERT_TARGETS:
        raise FileToolError(f"فرمت مقصد پشتیبانی نمی‌شود. گزینه‌ها: {', '.join(CONVERT_TARGETS)}")
    group = file_group(detect_file_type(data, filename))

    from . import converters

    if group == "audio":
        return converters.convert_audio(data, filename, target)

    if group == "img":
        if target == "pdf":
            return image_to_pdf(data, filename)
        if target == "txt":
            return ocr_image(data, language=resolve_ocr_language(""), filename=filename)
        if target in converters.IMAGE_TARGETS:
            return converters.convert_image(data, filename, target)
        raise FileToolError("از تصویر فقط می‌شود به PDF، متن (OCR)، PNG، JPG یا WEBP تبدیل کرد.")

    if group == "pdf" and target in {"png", "jpg"}:
        if target == "png":
            return pdf_to_png(data, filename)
        return converters.pdf_to_jpg(data, filename)

    if group == "xlsx":
        rows = converters.read_xlsx_rows(data)
        if target == "csv":
            return FileResult(
                data=converters.rows_to_csv(rows).encode("utf-8"),
                filename="converted.csv",
                mime_type="text/csv",
                summary="🔄 تبدیل Excel به CSV انجام شد.",
            )
        if target in {"txt", "md", "pdf", "docx"}:
            return convert_text(converters.rows_to_text(rows), target)
        raise FileToolError("از Excel فقط می‌شود به TXT، CSV، PDF یا DOCX تبدیل کرد.")

    if group == "pptx":
        if target in {"txt", "md", "pdf", "docx"}:
            return convert_text(converters.pptx_to_text(data), target)
        raise FileToolError("از PowerPoint فقط می‌شود به TXT، PDF یا DOCX تبدیل کرد.")

    if target in converters.IMAGE_TARGETS or target in converters.AUDIO_TARGETS:
        raise FileToolError("برای این فرمت مقصد، ابتدا فایل را به PDF یا TXT تبدیل کنید.")

    return convert_text(extract_text(data, filename), target)


def merge_pdfs(files: list[tuple[str, bytes]]) -> FileResult:
    """Merge several PDFs into one, using ``pypdf``.

    Args:
        files: ``(filename, bytes)`` pairs, in order.

    Returns:
        A :class:`FileResult` with the merged PDF bytes.

    Raises:
        FileToolError: If no file was given or merging failed.
    """
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    if not files:
        raise FileToolError("فایلی برای ادغام ارسال نشده است.")

    def _parse(item: tuple[str, bytes]):
        """Parse one input PDF — the expensive half of a merge, and it does not
        depend on its neighbours, so it runs on worker threads."""
        name, data = item
        try:
            return name, PdfReader(io.BytesIO(data))
        except Exception as exc:
            raise FileToolError(f"ادغام فایل {name} ممکن نشد: {exc}") from exc

    if len(files) > 1:
        with ThreadPoolExecutor(max_workers=min(len(files), 8)) as pool:
            parsed = list(pool.map(_parse, files))
    else:
        parsed = [_parse(files[0])]

    writer = PdfWriter()
    total = 0
    for name, reader in parsed:
        try:
            for page in reader.pages:
                writer.add_page(page)
            total += len(reader.pages)
        except Exception as exc:
            raise FileToolError(f"ادغام فایل {name} ممکن نشد: {exc}") from exc
    buffer = io.BytesIO()
    writer.write(buffer)
    return FileResult(
        data=buffer.getvalue(),
        filename="merged.pdf",
        mime_type="application/pdf",
        summary=f"🧩 {len(files)} فایل با هم ادغام شد ({total} صفحه).",
        stats={"files": len(files), "pages": total},
    )


def split_pdf(data: bytes, every: int = 1, filename: str = "") -> FileResult:
    """Split a PDF into chunks of ``every`` pages and zip the result.

    Args:
        data: Source PDF bytes.
        every: Pages per chunk (≥1).

    Returns:
        A :class:`FileResult` with a ZIP archive of the parts.

    Raises:
        FileToolError: If ``every`` is invalid or the PDF cannot be split.
    """
    import zipfile

    require_pdf(data, filename, action="تقسیم PDF")
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    every = max(1, int(every))
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PDF ممکن نشد: {exc}") from exc
    if not reader.pages:
        raise FileToolError("فایل PDF هیچ صفحه‌ای ندارد.")

    buffer = io.BytesIO()
    parts = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for start in range(0, len(reader.pages), every):
            writer = PdfWriter()
            for page in reader.pages[start : start + every]:
                writer.add_page(page)
            part = io.BytesIO()
            writer.write(part)
            parts += 1
            archive.writestr(f"part-{parts}.pdf", part.getvalue())
    return FileResult(
        data=buffer.getvalue(),
        filename="split.zip",
        mime_type="application/zip",
        summary=f"✂️ فایل به {parts} بخش تقسیم شد.",
        stats={"parts": parts, "pages": len(reader.pages)},
    )


def compress_pdf(
    data: bytes,
    max_image_dimension: int = 1200,
    jpeg_quality: int = 70,
    filename: str = "",
) -> FileResult:
    """Compress a PDF with ``pikepdf`` — downsamples images and re-encodes streams.

    Images stored as ASCII85+JPEG (the common reportlab output) are decoded,
    downscaled with Pillow, re-encoded as JPEG, and written back into the PDF.

    Args:
        data: Raw PDF bytes.
        max_image_dimension: Maximum width/height for images (larger ones are scaled down).
        jpeg_quality: JPEG quality for re-encoded images (1–100).

    Returns:
        A :class:`FileResult` with the compressed PDF bytes.

    Raises:
        FileToolError: If ``pikepdf`` is missing or the PDF cannot be processed.
    """
    require_pdf(data, filename, action="فشرده‌سازی PDF")
    try:
        import pikepdf
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pikepdf نصب نیست (pip install pikepdf).") from exc
    buffer = io.BytesIO()
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages:
                for image_name in page.get_images():
                    xobj = page["/Resources"]["/XObject"][image_name]
                    try:
                        raw = xobj.read_raw_bytes()
                        jpeg_bytes = _decode_ascii85_jpeg(raw)
                        if jpeg_bytes is None:
                            continue
                        from PIL import Image  # lazy: keeps startup cheap

                        pil_image = Image.open(io.BytesIO(jpeg_bytes))
                        pil_image = _downscale(pil_image, max_image_dimension)
                        new_bytes = _to_jpeg_bytes(pil_image, jpeg_quality)
                        if new_bytes:
                            xobj.write(new_bytes)
                    except Exception:  # noqa: BLE001 - skip unprocessable images
                        continue
            pdf.save(
                buffer,
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
            )
    except Exception as exc:
        raise FileToolError(f"فشرده‌سازی PDF ممکن نشد: {exc}") from exc
    out = buffer.getvalue()
    saving = 100 - (len(out) * 100 // max(1, len(data)))
    return FileResult(
        data=out,
        filename="compressed.pdf",
        mime_type="application/pdf",
        summary=f"🗜 فایل فشرده شد: {len(data):,} → {len(out):,} بایت ({saving}٪ کاهش).",
        stats={"before": len(data), "after": len(out)},
    )


def _decode_ascii85_jpeg(raw: bytes) -> bytes | None:
    """Decode ASCII85-encoded JPEG bytes from a pikepdf stream.

    Args:
        raw: Raw stream bytes (ASCII85 + DCTDecode).

    Returns:
        Decoded JPEG bytes, or ``None`` when the format is not ASCII85.
    """
    import base64

    try:
        return base64.a85decode(raw, adobe=True)
    except Exception:  # noqa: BLE001
        return None


def _downscale(image: object, max_dimension: int) -> object:
    """Scale an image down so neither side exceeds ``max_dimension``.

    Args:
        image: Pillow image.
        max_dimension: Maximum width/height.

    Returns:
        The (possibly resized) image.
    """
    width, height = image.size  # type: ignore[attr-defined]
    if width <= max_dimension and height <= max_dimension:
        return image
    ratio = min(max_dimension / width, max_dimension / height)
    new_size = (int(width * ratio), int(height * ratio))
    return image.resize(new_size)  # type: ignore[attr-defined]


def _to_jpeg_bytes(image: object, quality: int) -> bytes | None:
    """Re-encode a Pillow image as JPEG bytes.

    Args:
        image: Pillow image.
        quality: JPEG quality (1–100).

    Returns:
        JPEG bytes, or ``None`` on failure.
    """
    try:
        if image.mode not in {"RGB", "L"}:  # type: ignore[attr-defined]
            image = image.convert("RGB")  # type: ignore[attr-defined]
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality)  # type: ignore[attr-defined]
        return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return None


#: Minimum width/height an image is upscaled to before OCR. Tesseract needs
#: roughly 300 DPI; phone photos of a page are often well below that.
OCR_MIN_SIDE = 1000

#: Hard cap so a huge photo cannot blow up memory.
OCR_MAX_SIDE = 3000


def open_image(data: bytes):
    """Open an image, transparently supporting HEIC/HEIF (iPhone) files.

    Pillow cannot read HEIC by default; ``pillow-heif`` registers an extra
    decoder. If it is not installed we still try Pillow, and only then report a
    helpful error.

    Args:
        data: Raw image bytes.

    Returns:
        A ``PIL.Image``.

    Raises:
        FileToolError: When the format is unsupported or the library is missing.
    """
    from PIL import Image

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except Exception:  # pragma: no cover - optional dependency
        pass

    try:
        return Image.open(io.BytesIO(data))
    except FileToolError:
        raise
    except Exception as exc:
        if _is_heif(data):
            raise FileToolError(
                "خواندن فایل HEIC/HEIF ممکن نشد. "
                "بسته pillow-heif را نصب کنید: pip install pillow-heif"
            ) from exc
        raise FileToolError(f"خواندن تصویر ممکن نشد: {exc}") from exc


def _is_heif(data: bytes) -> bool:
    """Return whether the bytes look like a HEIF/HEIC container.

    Args:
        data: Raw file bytes.

    Returns:
        ``True`` when the HEIF brand marker is present.
    """
    if len(data) < 12:
        return False
    return data[4:8] == b"ftyp" and data[8:12] in {
        b"heic",
        b"heix",
        b"hevc",
        b"hevx",
        b"mif1",
        b"msf1",
    }


def _prepare_base_image(data: bytes):
    """Load an image and apply orientation, size and contrast fixes.

    Handles the three problems that ruin phone photos: wrong EXIF rotation,
    text that is too small, and uneven lighting.

    Args:
        data: Raw image bytes.

    Returns:
        A greyscale ``PIL.Image``.

    Raises:
        FileToolError: If the image cannot be decoded.
    """
    from PIL import Image, ImageOps

    try:
        image = open_image(data)
        image = ImageOps.exif_transpose(image)
    except Exception as exc:
        raise FileToolError(f"خواندن تصویر ممکن نشد: {exc}") from exc

    grey = image.convert("L")

    # Upscale small photos; Tesseract does much better on bigger glyphs.
    width, height = grey.size
    longest = max(width, height)
    shortest = min(width, height)
    if 0 < longest < OCR_MAX_SIDE and (shortest < OCR_MIN_SIDE or longest < OCR_MIN_SIDE * 2):
        factor = min(4.0, OCR_MIN_SIDE / max(1, longest))
        if factor > 1.05:
            grey = grey.resize(
                (int(width * factor), int(height * factor)),
                Image.LANCZOS,  # type: ignore[attr-defined]
            )

    # Stretch the contrast: blackboard photos are often dim or washed out.
    try:
        from PIL import ImageOps as _Ops

        grey = _Ops.autocontrast(grey, cutoff=1)
    except Exception:  # pragma: no cover - very old Pillow
        pass
    return grey


def _binarize(image, threshold: int = 128):
    """Binarise an image with a fixed threshold.

    Args:
        image: Greyscale ``PIL.Image``.
        threshold: Cut-off value (0–255).

    Returns:
        A black/white ``PIL.Image``.
    """
    return image.point(lambda px: 255 if px > threshold else 0, mode="1")


def _ocr_variants(image) -> list:
    """Build the preprocessing variants tried for one image.

    Tesseract behaves very differently on clean, high-contrast text versus
    dim photos, so several cheap variants are generated and the best result
    wins.

    Args:
        image: Prepared greyscale image.

    Returns:
        A list of ``(name, image)`` pairs.
    """
    variants = [("enhanced", image)]
    try:
        variants.append(("binarized", _binarize(image, 140)))
    except Exception:  # pragma: no cover
        pass
    return variants


def _score_ocr(text: str) -> float:
    """Score a candidate OCR result so the best variant can be chosen.

    Prefers more recognised words and penalises text that is mostly noise
    (few letters per character).

    Args:
        text: Candidate text.

    Returns:
        A quality score (higher is better).
    """
    stripped = (text or "").strip()
    if not stripped:
        return 0.0
    words = stripped.split()
    letters = sum(1 for ch in stripped if ch.isalpha())
    digits = sum(1 for ch in stripped if ch.isdigit())
    # Word count dominates; the ratio rewards text over speckle.
    return len(words) + (letters + digits) / max(1, len(stripped)) * 2


#: Language shortcuts accepted by ``/ocr``.
OCR_LANGUAGES: dict[str, str] = {
    "fa": "fas",
    "fas": "fas",
    "فارسی": "fas",
    "en": "eng",
    "eng": "eng",
    "english": "eng",
    "انگلیسی": "eng",
    "both": "fas+eng",
    "all": "fas+eng",
    "هر دو": "fas+eng",
}


def resolve_ocr_language(argument: str = "", default: str = "fas+eng") -> str:
    """Turn a user's language argument into a Tesseract language string.

    Args:
        argument: Raw text typed after ``/ocr`` (e.g. ``fa`` or ``انگلیسی``).
        default: Language used when the argument is empty or unknown.

    Returns:
        A Tesseract language string such as ``fas`` or ``fas+eng``.
    """
    key = (argument or "").strip().lower()
    if not key:
        return default
    return OCR_LANGUAGES.get(key, default)


#: Installed Tesseract languages (queried once, then cached).
_TESSERACT_LANGS: list[str] | None = None


def _tessdata_dirs() -> list[Path]:
    """Directories where Tesseract keeps its ``*.traineddata`` language data.

    Returns:
        Candidate directories, in the order they should be inspected.
    """
    dirs: list[Path] = []
    prefix = os.getenv("TESSDATA_PREFIX", "").strip()
    if prefix:
        dirs.append(Path(prefix))
        dirs.append(Path(prefix) / "tessdata")
    dirs.extend(
        [
            Path("/usr/share/tessdata"),
            Path("/usr/local/share/tessdata"),
            Path("/opt/homebrew/share/tessdata"),
        ]
    )
    # Debian/Ubuntu keep one directory per tesseract version.
    dirs.extend(sorted(Path("/usr/share").glob("tesseract-ocr/*/tessdata")))
    return dirs


def _languages_on_disk() -> list[str]:
    """Language codes shipped as ``*.traineddata`` (no subprocess)."""
    for directory in _tessdata_dirs():
        if not directory.is_dir():
            continue
        names = sorted(p.stem for p in directory.glob("*.traineddata"))
        if names:
            return names
    return []


def available_ocr_languages() -> list[str]:
    """Languages the installed Tesseract can actually load (cached).

    The list is read from the tessdata directory because spawning
    ``tesseract --list-langs`` costs a quarter of a second — far too much for
    the first OCR of a request. Only when no data directory is found does it
    fall back to asking Tesseract itself (which also tells us, by failing,
    that the binary is missing).

    Returns:
        Language codes such as ``["eng", "fas"]``; empty when Tesseract or its
        data is missing.
    """
    global _TESSERACT_LANGS
    if _TESSERACT_LANGS is None:
        # Cross-process cache: the fallback below spawns ``tesseract
        # --list-langs`` (≈266 ms), which every worker would otherwise pay
        # on its first OCR. 1 hour matches the other derived-value caches.
        cached = _derived_get("files:ocr_langs")
        if isinstance(cached, list):
            _TESSERACT_LANGS = list(cached)
            return list(_TESSERACT_LANGS)
        names = _languages_on_disk()
        if not names:  # pragma: no cover - only on machines without tessdata
            try:
                import pytesseract

                names = list(pytesseract.get_languages(config=""))
            except Exception:
                names = []
        _TESSERACT_LANGS = [name for name in names if name and name != "osd"]
        _derived_set("files:ocr_langs", _TESSERACT_LANGS)
    return list(_TESSERACT_LANGS)


def pick_ocr_language(requested: str = "fas+eng") -> str:
    """Return the requested OCR language, or the closest one actually installed.

    Tesseract only ships the language data the system installed (``eng``,
    ``fas``, …); asking for a missing one fails *every* variant of a photo.
    Instead the request is downgraded to a language this machine can load.

    Args:
        requested: Language string the user asked for (e.g. ``fas+eng``).

    Returns:
        A language string Tesseract can load.

    Raises:
        FileToolError: When the machine has no usable OCR language data.
    """
    available = available_ocr_languages()
    if not available:
        raise FileToolError(
            "موتور Tesseract یا زبان‌های آن نصب نیست. "
            "نصب: sudo apt install tesseract-ocr tesseract-ocr-eng "
            "tesseract-ocr-fas (راهنما: docs/INSTALL_OCR.md)."
        )
    wanted = [lang for lang in (requested or "").split("+") if lang]
    present = [lang for lang in wanted if lang in available]
    if present:
        return "+".join(present)
    # English first (Latin script covers most photos), then anything usable.
    for preferred in ("eng", "fas"):
        if preferred in available:
            return preferred
    return available[0]


def ocr_image(data: bytes, language: str = "fas+eng", filename: str = "") -> FileResult:
    """Recognise text in an image, preferring the AI vision gateway.

    Persian script is where local Tesseract is weakest: the joined letterforms
    of ی/ک and the Persian ی/ي shapes are routinely misread, which then poisons
    every downstream text tool. The **vision gateway** is therefore tried
    first — it is the accurate path and needs no system packages. Local
    Tesseract remains as a fallback for deployments with no AI key or when the
    gateway call fails, and its multi-variant preprocessing is kept for that
    path.

    Args:
        data: Image bytes.
        language: Tesseract language code (downgraded when not installed,
            see :func:`pick_ocr_language`).
        filename: Original file name (used for the vision MIME type).

    Returns:
        A :class:`FileResult` with the recognised text.

    Raises:
        FileToolError: If neither the gateway nor Tesseract can read anything.
    """
    # 1) The accurate path: the core AI/vision gateway, no local dependency.
    if is_configured():
        vision = transcribe_image(data, filename)
        if vision.used and vision.text.strip():
            return _ocr_result(
                vision.text.strip(),
                "vision",
                {"variant": "vision", "source": "vision"},
                filename,
            )

    try:
        import pytesseract
    except ImportError:
        pytesseract = None  # type: ignore[assignment]

    if pytesseract is None:
        raise FileToolError(
            "برای تشخیص متن فارسی، هوش مصنوعی باید تنظیم باشد "
            "(راهنما: docs/INSTALL_OCR.md برای راه‌اندازی محلی)."
        )

    language = pick_ocr_language(language)

    base = _prepare_base_image(data)

    variants = _ocr_variants(base)
    # Tesseract is a slow C call, so the variants are run in a thread pool
    # instead of one after the other: the wall-clock cost is the slowest
    # variant rather than the sum of all of them.
    errors: list[str] = []

    def _run(item: tuple[str, object]) -> tuple[str, str, str]:
        """OCR one variant, capturing the error instead of raising."""
        name, variant = item
        try:
            return name, pytesseract.image_to_string(variant, lang=language), ""
        except Exception as exc:  # tesseract binary / language data missing
            return name, "", str(exc)

    with ThreadPoolExecutor(max_workers=min(4, len(variants) or 1)) as pool:
        results = list(pool.map(_run, variants))

    best_text = ""
    best_score = -1.0
    best_variant = "enhanced"
    for name, raw, error in results:
        if error:
            errors.append(error)
            continue
        text = (raw or "").strip()
        score = _score_ocr(text)
        if score > best_score:
            best_score, best_text, best_variant = score, text, name

    if best_score < 0:
        detail = errors[0] if errors else "خطای نامشخص"
        raise FileToolError(
            f"موتور Tesseract در دسترس نیست: {detail} (راهنما: docs/INSTALL_OCR.md)"
        )

    # Handwriting, diagrams and blurry photos defeat Tesseract; ask a vision
    # model instead when one is configured. Any failure keeps the OCR text.
    source = "ocr"
    if should_try(best_text, best_score, language):
        vision = transcribe_image(data, filename)
        if vision.used:
            best_text = vision.text
            best_score = _score_ocr(best_text)
            source = "vision"

    method = best_variant if source == "ocr" else "vision"
    return _ocr_result(
        best_text,
        method,
        {"variant": best_variant, "score": best_score, "source": source},
        filename,
    )


def _ocr_result(text: str, method: str, stats: dict, filename: str) -> FileResult:
    """Build the ``FileResult`` of a recognition run.

    The recognised text always travels as a ``.txt`` document as well as a chat
    preview: Persian text is right-to-left and Telegram truncates long messages,
    so the chat alone is neither complete nor readable.

    Args:
        text: The recognised text.
        method: Which engine produced it (``vision`` or a variant name).
        stats: Extra diagnostics stored on the result.
        filename: Original file name (drives the ``.txt`` name).

    Returns:
        A ``FileResult`` carrying the text and a UTF-8 ``.txt`` payload.
    """
    from .projects import extract_to_txt

    words = len(text.split())
    preview = text.strip()[:400] or "متنی تشخیص داده نشد."
    if len(text.strip()) > 400:
        preview += " …"
    return FileResult(
        # The full text stays in ``text`` — that is what the download, the
        # cache and the downstream text tools consume. The compact human
        # report lives in ``summary`` so the chat shows a clean card.
        text=text,
        data=extract_to_txt(text, filename),
        filename=f"{Path(filename).stem or 'ocr'}.txt",
        mime_type="text/plain",
        summary=(
            f"🔍 متن تصویر استخراج شد — {words:,} کلمه (روش: {method})\n"
            f"🖼️ فایل: {filename}\n\n"
            f"── پیش‌نمایش ──\n{preview}\n\n"
            f"متن کامل به‌صورت فایل .txt (UTF-8) ارسال شد."
        ),
        stats={"words": words, "characters": len(text), **stats},
    )


# ---------------------------------------------------------------------------
# Image tools (Pillow)
# ---------------------------------------------------------------------------


def _with_white_background(image: object) -> object:
    """Flatten an image onto white so JPEG encoding keeps the colours right.

    Args:
        image: Pillow image (possibly with an alpha channel or a palette).

    Returns:
        An RGB image ready to be saved as JPEG.
    """
    from PIL import Image

    mode = str(getattr(image, "mode", "RGB"))
    if mode in {"RGBA", "LA"}:
        image = image.convert("RGBA")  # type: ignore[attr-defined]
        background = Image.new("RGB", image.size, (255, 255, 255))  # type: ignore[attr-defined]
        background.paste(image, mask=image.split()[-1])  # type: ignore[attr-defined]
        return background
    if mode != "RGB":
        return image.convert("RGB")  # type: ignore[attr-defined]
    return image


def resize_image(data: bytes, spec: str = "") -> FileResult:
    """Resize an image to the dimensions the user asked for.

    Two shapes are accepted: ``800`` scales the longest side to 800 pixels
    keeping the ratio, ``800x600`` forces exactly those dimensions.

    Args:
        data: Image bytes.
        spec: Target size, e.g. ``800`` or ``800x600``.

    Returns:
        A :class:`FileResult` with the resized image.

    Raises:
        FileToolError: When the spec is missing/invalid or the image is bad.
    """
    from PIL import Image  # noqa: F401 - imported here so startup stays lazy

    cleaned = (spec or "").strip().lower().replace("×", "x").replace("*", "x")
    if not cleaned:
        raise FileToolError("ابعاد مورد نظر را بفرستید، مثلاً 800 یا 800x600.")
    width = height = 0
    if "x" in cleaned:
        raw_w, _, raw_h = cleaned.partition("x")
        if not raw_w.strip().isdigit() or not raw_h.strip().isdigit():
            raise FileToolError("قالب ابعاد نامفهوم است — مثلاً 800x600.")
        width, height = int(raw_w), int(raw_h)
    elif cleaned.isdigit():
        width = height = int(cleaned)
    else:
        raise FileToolError("قالب ابعاد نامفهوم است — مثلاً 800 یا 800x600.")
    if not (1 <= width <= 10000 and 1 <= height <= 10000):
        raise FileToolError("ابعاد باید بین ۱ تا ۱۰۰۰۰ پیکسل باشد.")

    image = open_image(data)
    original_format = str(getattr(image, "format", "") or "")
    try:
        old_width, old_height = image.size
        if "x" in cleaned:
            box = (width, height)
        else:
            longest = max(old_width, old_height)
            ratio = width / longest if longest else 1
            box = (max(1, int(old_width * ratio)), max(1, int(old_height * ratio)))
        resized = image.resize(box, getattr(Image, "LANCZOS", 1))
        if original_format == "PNG":
            buffer = io.BytesIO()
            resized.save(buffer, format="PNG")
            payload, output_name, mime = buffer.getvalue(), "resized.png", "image/png"
        else:
            payload = _to_jpeg_bytes(_with_white_background(resized), 90) or b""
            output_name, mime = "resized.jpg", "image/jpeg"
        if not payload:
            raise FileToolError("ذخیره تصویر تغییریافته ممکن نشد.")
    except FileToolError:
        raise
    except Exception as exc:
        raise FileToolError(f"تغییر اندازه تصویر ممکن نشد: {exc}") from exc
    finally:
        try:
            image.close()
        except Exception:  # pragma: no cover - Pillow tolerates close()
            pass

    return FileResult(
        data=payload,
        filename=output_name,
        mime_type=mime,
        summary=f"🎛 اندازه تصویر از {old_width}×{old_height} به {box[0]}×{box[1]} تغییر کرد.",
        stats={"width": box[0], "height": box[1]},
    )


def compress_image(data: bytes, quality: str | int = "70", filename: str = "") -> FileResult:
    """Re-encode an image as JPEG so it gets much smaller.

    A re-encode is not always a win (flat graphics, already-compressed files):
    when the JPEG comes out no smaller than the input, the **original** bytes
    are returned instead of handing the user a bigger file than they sent.

    Args:
        data: Image bytes.
        quality: JPEG quality (10–95); anything unparseable means 70.
        filename: Original name, kept when the input is returned unchanged.

    Returns:
        A :class:`FileResult` with the smaller JPEG — or the original image.

    Raises:
        FileToolError: When the image cannot be opened or saved.
    """
    try:
        value = int(str(quality).strip())
    except (TypeError, ValueError):
        value = 70
    value = max(10, min(95, value))

    image = open_image(data)
    try:
        old_width, old_height = image.size
        payload = _to_jpeg_bytes(_with_white_background(image), value)
    finally:
        try:
            image.close()
        except Exception:  # pragma: no cover - Pillow tolerates close()
            pass
    if not payload:
        raise FileToolError("فشرده‌سازی تصویر ممکن نشد.")

    if len(payload) >= len(data):
        # Nothing to gain: the input is already the smaller file.
        kind = detect_file_type(data, filename)
        return FileResult(
            data=data,
            filename=Path(filename).name if filename else f"image.{kind}",
            mime_type=_MIME_BY_TYPE.get(kind, "application/octet-stream"),
            summary=(
                f"🗜️ حجم تصویر {old_width}×{old_height} با کیفیت {value} کم نشد "
                f"({human_size(len(data))}) — فایل اصلی برگردانده شد."
            ),
            stats={"quality": value, "saved": 0},
        )

    saved = len(data) - len(payload)
    return FileResult(
        data=payload,
        filename="compressed.jpg",
        mime_type="image/jpeg",
        summary=(
            f"🗜️ حجم تصویر {old_width}×{old_height} با کیفیت {value} — "
            f"کاهش {human_size(saved)} ({human_size(len(data))} ← {human_size(len(payload))})."
        ),
        stats={"quality": value, "saved": saved},
    )


# ---------------------------------------------------------------------------
# PDF tools (pypdf + reportlab)
# ---------------------------------------------------------------------------


def _parse_pages(spec: str, total: int) -> list[int]:
    """Turn a user page spec (``1-3,5``) into sorted zero-based indices.

    Args:
        spec: Page numbers as typed by the user (1-based, comma separated).
        total: Number of pages in the document.

    Returns:
        Zero-based page indices in the order the user asked for.

    Raises:
        FileToolError: For a malformed spec or a page outside the document.
    """
    cleaned = (spec or "").strip().replace("،", ",").replace(" ", "")
    if not cleaned:
        raise FileToolError("شماره صفحات را بفرستید، مثلاً 1-3 یا 2,5.")
    picked: list[int] = []
    for chunk in cleaned.split(","):
        if not chunk:
            continue
        if "-" in chunk:
            raw_start, _, raw_end = chunk.partition("-")
            if not raw_start.isdigit() or not raw_end.isdigit():
                raise FileToolError(f"قالب شماره صفحه نامفهوم است: {chunk}")
            start, end = int(raw_start), int(raw_end)
            if start > end:
                start, end = end, start
            numbers = list(range(start, end + 1))
        elif chunk.isdigit():
            numbers = [int(chunk)]
        else:
            raise FileToolError(f"قالب شماره صفحه نامفهوم است: {chunk}")
        for number in numbers:
            if number < 1 or number > total:
                raise FileToolError(f"صفحه {number} خارج از محدوده است (۱ تا {total}).")
            if number not in picked:
                picked.append(number)
    if not picked:
        raise FileToolError("هیچ صفحه‌ای انتخاب نشده است.")
    return [number - 1 for number in picked]


def _open_pdf(data: bytes, filename: str = "", *, action: str = ""):
    """Open a PDF for reading, translating every failure into a tool error.

    The type is resolved from the **bytes** first, so an image never reaches
    ``pypdf``: that produced opaque «Stream has ended unexpectedly» errors
    instead of something a user could act on.

    Args:
        data: Raw PDF bytes.
        filename: Source file name (used by the type check).
        action: Human name of the tool, used in the error message.

    Returns:
        A ``pypdf`` reader.

    Raises:
        FileToolError: When pypdf is missing, or the payload is not a PDF.
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست (pip install pypdf).") from exc

    require_pdf(data, filename, action=action)

    try:
        # The payload is copied into an owned buffer: pypdf may keep reading
        # lazily, and handing it a stream that is closed mid-read is exactly
        # what produced "Stream has ended unexpectedly".
        return PdfReader(io.BytesIO(bytes(data)))
    except FileToolError:
        raise
    except Exception as exc:
        raise FileToolError(f"خواندن فایل PDF ممکن نشد: {exc}") from exc


def _write_pdf(reader, *, password: str = "") -> bytes:
    """Copy every page of ``reader`` into a fresh PDF.

    Args:
        reader: Source reader (already decrypted when it was encrypted).
        password: When non-empty, the result is encrypted with it.

    Returns:
        The new PDF bytes.

    Raises:
        FileToolError: When the writer cannot produce the file.
    """
    try:
        from pypdf import PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    if password:
        writer.encrypt(user_password=password)
    buffer = io.BytesIO()
    try:
        writer.write(buffer)
    except Exception as exc:
        raise FileToolError(f"ساخت فایل PDF ممکن نشد: {exc}") from exc
    return buffer.getvalue()


def pdf_set_password(data: bytes, password: str = "", remove: bool = False) -> FileResult:
    """Lock a PDF with a password, or unlock one.

    Args:
        data: Raw PDF bytes.
        password: Password to set (lock) or to open the file with (unlock).
        remove: ``True`` strips the protection instead of adding it.

    Returns:
        A :class:`FileResult` with the protected/unprotected PDF.

    Raises:
        FileToolError: For a missing password, a wrong password or a file that
            is already in the other state.
    """
    secret = (password or "").strip()
    if not secret:
        raise FileToolError("رمز عبور را بفرستید (مثلاً /pdf_lock رمز_من).")
    reader = _open_pdf(data)
    if reader.is_encrypted:
        if not remove:
            raise FileToolError("این فایل از قبل قفل است؛ ابتدا /pdf_unlock بزنید.")
        if not reader.decrypt(secret):
            raise FileToolError("رمز عبور اشتباه است.")
    elif remove:
        raise FileToolError("این فایل قفل نیست.")
    payload = _write_pdf(reader, password="" if remove else secret)
    if remove:
        return FileResult(
            data=payload,
            filename="unprotected.pdf",
            mime_type="application/pdf",
            summary="🔓 رمز عبور از فایل PDF برداشته شد.",
        )
    return FileResult(
        data=payload,
        filename="protected.pdf",
        mime_type="application/pdf",
        summary="🔒 فایل PDF با رمز عبور محافظت شد.",
        stats={"pages": len(reader.pages)},
    )


def _watermark_page(width: float, height: float, text: str):
    """Build one diagonal watermark page sized exactly like a target page.

    Args:
        width: Target page width in points.
        height: Target page height in points.
        text: Watermark text.

    Returns:
        A ``pypdf`` page carrying the text.

    Raises:
        FileToolError: When reportlab is missing.
    """
    try:
        from pypdf import PdfReader
        from reportlab.lib.colors import Color
        from reportlab.pdfgen import canvas
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه reportlab/pypdf نصب نیست.") from exc
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(width, height))
    pdf.saveState()
    pdf.translate(width / 2, height / 2)
    pdf.rotate(45)
    pdf.setFillColor(Color(0.4, 0.4, 0.4, alpha=0.25))
    font_size = max(14.0, min(width, height) / max(4, len(text)))
    pdf.setFont("Helvetica", font_size)
    pdf.drawCentredString(0, 0, text[:80])
    pdf.restoreState()
    pdf.save()
    return PdfReader(io.BytesIO(buffer.getvalue())).pages[0]


def pdf_watermark(data: bytes, text: str = "") -> FileResult:
    """Stamp a diagonal text watermark over every page of a PDF.

    Args:
        data: Raw PDF bytes.
        text: Watermark text (Persian is written with a Latin font fallback).

    Returns:
        A :class:`FileResult` with the watermarked PDF.

    Raises:
        FileToolError: For an empty watermark or an unreadable PDF.
    """
    stamp = (text or "").strip()
    if not stamp:
        raise FileToolError("متن واترمارک را بفرستید (مثلاً /pdf_watermark DRAFT).")
    reader = _open_pdf(data)
    try:
        from pypdf import PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    count = len(writer.pages)
    # Merge onto the writer's own pages: pypdf's ``replace_contents`` warns
    # (and becomes unreliable) for pages that are still only in the reader.
    for page in writer.pages:
        box = page.mediabox
        overlay = _watermark_page(float(box.width), float(box.height), stamp)
        page.merge_page(overlay, over=True)
    buffer = io.BytesIO()
    try:
        writer.write(buffer)
    except Exception as exc:
        raise FileToolError(f"افزودن واترمارک ممکن نشد: {exc}") from exc
    return FileResult(
        data=buffer.getvalue(),
        filename="watermarked.pdf",
        mime_type="application/pdf",
        summary=f"💧 واترمارک «{stamp[:40]}» روی {count} صفحه اعمال شد.",
        stats={"pages": len(reader.pages)},
    )


def pdf_rotate(data: bytes, degrees: str | int = "90") -> FileResult:
    """Rotate every page of a PDF by a multiple of 90 degrees.

    Args:
        data: Raw PDF bytes.
        degrees: Rotation angle (``90``, ``180``, ``270``); defaults to 90.

    Returns:
        A :class:`FileResult` with the rotated PDF.

    Raises:
        FileToolError: When the angle is not a number or the PDF is unreadable.
    """
    raw = str(degrees or "90").strip()
    if not raw:
        raw = "90"
    try:
        angle = int(round(float(raw)))
    except ValueError as exc:
        raise FileToolError("زاویه باید عدد باشد، مثلاً 90 یا 180.") from exc
    if angle % 90:
        raise FileToolError("زاویه چرخش باید مضربی از ۹۰ باشد (۹۰، ۱۸۰، ۲۷۰).")
    angle %= 360
    if angle == 0:
        raise FileToolError("چرخش ۰ درجه معنایی ندارد — عدد دیگری بفرستید.")
    reader = _open_pdf(data)
    try:
        from pypdf import PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    writer = PdfWriter()
    for page in reader.pages:
        page.rotate(angle)
        writer.add_page(page)
    buffer = io.BytesIO()
    try:
        writer.write(buffer)
    except Exception as exc:
        raise FileToolError(f"چرخاندن صفحات ممکن نشد: {exc}") from exc
    return FileResult(
        data=buffer.getvalue(),
        filename="rotated.pdf",
        mime_type="application/pdf",
        summary=f"🔄 {len(reader.pages)} صفحه {angle} درجه چرخانده شد.",
        stats={"pages": len(reader.pages), "angle": angle},
    )


def pdf_edit_pages(data: bytes, spec: str = "", keep: bool = True) -> FileResult:
    """Keep only some pages of a PDF, or drop exactly those pages.

    Args:
        data: Raw PDF bytes.
        spec: Page numbers (1-based), e.g. ``1-3,5``.
        keep: ``True`` keeps the listed pages, ``False`` removes them.

    Returns:
        A :class:`FileResult` with the edited PDF.

    Raises:
        FileToolError: For a bad spec or when no page would be left.
    """
    reader = _open_pdf(data)
    total = len(reader.pages)
    chosen = set(_parse_pages(spec, total))
    wanted = (
        [index for index in range(total) if index in chosen]
        if keep
        else [index for index in range(total) if index not in chosen]
    )
    if not wanted:
        raise FileToolError("بعد از این عملیات هیچ صفحه‌ای باقی نمی‌ماند.")
    try:
        from pypdf import PdfWriter
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pypdf نصب نیست.") from exc
    writer = PdfWriter()
    for index in wanted:
        writer.add_page(reader.pages[index])
    buffer = io.BytesIO()
    try:
        writer.write(buffer)
    except Exception as exc:
        raise FileToolError(f"ویرایش صفحات ممکن نشد: {exc}") from exc
    if keep:
        summary = f"✂️ {len(wanted)} صفحه از {total} صفحه استخراج شد."
        name = "pages.pdf"
    else:
        summary = f"🗑 {len(chosen)} صفحه حذف شد؛ {len(wanted)} صفحه باقی ماند."
        name = "removed-pages.pdf"
    return FileResult(
        data=buffer.getvalue(),
        filename=name,
        mime_type="application/pdf",
        summary=summary,
        stats={"pages": len(wanted), "total": total},
    )


# ---------------------------------------------------------------------------
# Line tools (pure standard library)
# ---------------------------------------------------------------------------


def _is_number(line: str) -> bool:
    """Whether a line is a plain number (``3``, ``-2.5``, ``۴`` excluded).

    Args:
        line: One line of text.

    Returns:
        ``True`` when it parses as a float.
    """
    try:
        float(line)
    except ValueError:
        return False
    return True


def sort_lines_text(text: str) -> str:
    """Sort the lines of a text — numerically when they all are numbers.

    Args:
        text: Source text.

    Returns:
        The sorted text (empty lines are dropped).
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if lines and all(_is_number(line.strip()) for line in lines):
        return "\n".join(sorted(lines, key=lambda line: float(line.strip())))
    return "\n".join(sorted(lines, key=str.casefold))


def fix_persian_text(text: str) -> str:
    """Replace the Arabic characters that break Persian typography.

    ``ي`` → ``ی`` and ``ك`` → ``ک`` (the two letters every copy-paste from an
    Arabic source gets wrong), plus the Persian/Arabic digit forms.

    Args:
        text: Source text.

    Returns:
        The corrected text.
    """
    table = str.maketrans(
        {
            "ي": "ی",
            "ك": "ک",
            "ى": "ی",
            "٤": "۴",
            "٥": "۵",
            "٦": "۶",
            "٧": "۷",
            "٨": "۸",
            "٩": "۹",
        }
    )
    return text.translate(table)


def number_lines_text(text: str) -> str:
    """Prefix every line with its number (``1.``, ``2.`` …).

    Args:
        text: Source text.

    Returns:
        The numbered text.
    """
    return "\n".join(f"{index}. {line}" for index, line in enumerate(text.splitlines(), 1))


def reverse_lines_text(text: str) -> str:
    """Reverse the order of the lines (the text of every line stays intact).

    Args:
        text: Source text.

    Returns:
        The text with its lines in reverse order.
    """
    return "\n".join(reversed(text.splitlines()))


# ---------------------------------------------------------------------------
# Password protection for *any* file, image watermarking, steganography
# ---------------------------------------------------------------------------


def _split_name(filename: str) -> tuple[str, str]:
    """Split an uploaded file name into ``(stem, extension)``.

    Args:
        filename: Name as sent by the user (``report.docx``).

    Returns:
        The stem without the dot and the lower-cased extension. Both parts may
        be empty when the name carries neither.
    """
    name = (filename or "").strip() or "file"
    if "." in name and not name.startswith("."):
        stem, ext = name.rsplit(".", 1)
        if stem and ext:
            return stem, ext.lower()
    return name, ""


def _aes_zip():
    """Import ``pyzipper`` (AES ZIP writer/reader) lazily.

    Returns:
        The imported module.

    Raises:
        FileToolError: When the dependency is not installed.
    """
    try:
        import pyzipper
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError("کتابخانه pyzipper نصب نیست (pip install pyzipper).") from exc
    return pyzipper


def archive_lock(data: bytes, filename: str = "", password: str = "") -> FileResult:
    """Protect any file with a password by wrapping it in an AES-256 ZIP.

    ZIP, DOCX, XLSX, images and PDFs all arrive as plain bytes, so one tool
    covers every "password-protect this document" request: the original file
    is stored inside an encrypted archive that 7-Zip, WinRAR, Windows Explorer
    and macOS Archive Utility all open natively.

    Args:
        data: Raw bytes of the file to protect.
        filename: Original name, kept as the archive entry name.
        password: Password required to open the archive.

    Returns:
        A :class:`FileResult` carrying the ``*_protected.zip`` bytes.

    Raises:
        FileToolError: For an empty file or a missing password.
    """
    check_size(data)
    secret = (password or "").strip()
    if not secret:
        raise FileToolError("رمز عبور را بفرستید (مثلاً /archive_lock رمز_من).")
    pyzipper = _aes_zip()
    stem, ext = _split_name(filename)
    entry = f"{stem}.{ext}" if ext else stem
    buffer = io.BytesIO()
    try:
        with pyzipper.AESZipFile(
            buffer, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
        ) as zf:
            zf.setpassword(secret.encode("utf-8"))
            zf.writestr(entry, data)
    except Exception as exc:
        raise FileToolError(f"ساخت آرشیو قفل‌دار ممکن نشد: {exc}") from exc
    return FileResult(
        data=buffer.getvalue(),
        filename=f"{stem}_protected.zip",
        mime_type="application/zip",
        summary=(
            "🔒 فایل داخل یک آرشیو ZIP با رمز AES-256 قرار گرفت "
            "(در ویندوز، مک و 7-Zip باز می‌شود)."
        ),
        stats={"protected": 1, "entry": entry},
    )


def archive_unlock(data: bytes, filename: str = "", password: str = "") -> FileResult:
    """Open a password-protected archive and return the file inside it.

    Args:
        data: Raw bytes of the archive.
        filename: Archive name (used to build the result name on failure paths).
        password: Password the archive was created with.

    Returns:
        A :class:`FileResult` with the original file bytes.

    Raises:
        FileToolError: For a missing password, a wrong password, an empty
            archive or bytes that are not an archive at all.
    """
    secret = (password or "").strip()
    if not secret:
        raise FileToolError("رمز عبور را بفرستید (مثلاً /archive_unlock رمز_من).")
    pyzipper = _aes_zip()
    try:
        with pyzipper.AESZipFile(io.BytesIO(data), "r") as zf:
            zf.setpassword(secret.encode("utf-8"))
            names = zf.namelist()
            if not names:
                raise FileToolError("این آرشیو خالی است.")
            entry = names[0]
            payload = zf.read(entry)
    except FileToolError:
        raise
    except Exception as exc:
        raise FileToolError("رمز عبور اشتباه است یا این فایل یک آرشیو قفل‌دار نیست.") from exc
    if not payload:
        raise FileToolError("فایل داخل آرشیو خالی است.")
    kind = detect_file_type(payload, entry)
    return FileResult(
        data=payload,
        filename=entry,
        mime_type=_MIME_BY_TYPE.get(kind, "application/octet-stream"),
        summary=f"🔓 قفل آرشیو باز شد — «{entry}» آزاد شد.",
        stats={"entries": len(names)},
    )


def image_watermark(data: bytes, text: str = "", filename: str = "") -> FileResult:
    """Stamp a repeating text watermark over an image.

    The text is tiled across the picture with a translucent light fill, so it
    stays visible in a thumbnail yet does not destroy the picture — the usual
    "sample / دسته‌کار" marking.

    Args:
        data: Raw image bytes.
        text: Watermark text (Persian or Latin).
        filename: Original name (kept for the result name).

    Returns:
        A :class:`FileResult` with the watermarked image (PNG for lossless
        sources, JPEG otherwise).

    Raises:
        FileToolError: For a missing watermark text or an unreadable image.
    """
    watermark = (text or "").strip()
    if not watermark:
        raise FileToolError("متن واترمارک را بفرستید (مثلاً DRAFT یا نمونه).")
    from PIL import Image, ImageDraw, ImageFont

    image = open_image(data)
    try:
        base = image.convert("RGBA")
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        width, height = base.size
        font_size = max(16, min(width, height) // 10)
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
        except OSError:  # pragma: no cover - font missing on some systems
            font = ImageFont.load_default()
        label = watermark[:60]
        box = draw.textbbox((0, 0), label, font=font)
        cell_w = max(box[2] - box[0], 1) + width // 6
        cell_h = max(box[3] - box[1], 1) + height // 4
        for top in range(-cell_h, height + cell_h, cell_h):
            for left in range(-cell_w, width + cell_w, cell_w):
                draw.text((left, top), label, font=font, fill=(255, 255, 255, 70))
        merged = Image.alpha_composite(base, overlay)
        stem, ext = _split_name(filename)
        keep_png = ext in {"png", "webp", "gif", "bmp"}
        buffer = io.BytesIO()
        if keep_png:
            merged.convert("RGB").save(buffer, format="PNG")
            out_name, out_mime = f"{stem}_marked.png", "image/png"
        else:
            merged.convert("RGB").save(buffer, format="JPEG", quality=92)
            out_name, out_mime = f"{stem}_marked.jpg", "image/jpeg"
    finally:
        image.close()
    return FileResult(
        data=buffer.getvalue(),
        filename=out_name,
        mime_type=out_mime,
        summary=f"💧 واترمارک «{label[:30]}» روی تصویر اعمال شد.",
        stats={"width": width, "height": height},
    )


#: Bytes holding the message length in :func:`steg_hide` (big-endian uint32).
STEG_HEADER_BYTES = 4


def steg_hide(data: bytes, text: str = "", filename: str = "") -> FileResult:
    """Hide a short text message inside a picture (least-significant bits).

    Each message byte overwrites the lowest bit of three consecutive RGB
    values, so the visible difference is imperceptible and the file stays a
    plain PNG that any viewer opens. The first four bytes store the message
    length, which is what :func:`steg_reveal` reads back.

    Args:
        data: Raw image bytes (any format Pillow reads).
        text: The message to hide.
        filename: Original name (kept for the result name).

    Returns:
        A :class:`FileResult`` with the PNG carrying the hidden message.

    Raises:
        FileToolError: When no message is given or the image is too small.
    """
    message = (text or "").strip()
    if not message:
        raise FileToolError("متن مخفی را بفرستید (مثلاً /steg_hide راز_من).")
    payload = message.encode("utf-8")
    blob = len(payload).to_bytes(STEG_HEADER_BYTES, "big") + payload
    image = open_image(data)
    try:
        rgb = image.convert("RGB")
        pixels = bytearray(rgb.tobytes())
        needed = len(blob) * 8
        if needed > len(pixels):
            raise FileToolError(
                f"پیام برای این تصویر طولانی است "
                f"(حداکثر {max(len(pixels) // 8 - STEG_HEADER_BYTES, 0)} بایت)."
            )
        for index in range(needed):
            byte = blob[index // 8]
            bit = (byte >> (7 - index % 8)) & 1
            pixels[index] = (pixels[index] & 0xFE) | bit
        from PIL import Image

        out = Image.frombytes("RGB", rgb.size, bytes(pixels))
        buffer = io.BytesIO()
        out.save(buffer, format="PNG")
        out.close()
        stem, _ = _split_name(filename)
    finally:
        image.close()
    return FileResult(
        data=buffer.getvalue(),
        filename=f"{stem}_hidden.png",
        mime_type="image/png",
        summary=f"🕵️ پیام ({len(payload)} بایت) داخل تصویر مخفی شد.",
        stats={"hidden_bytes": len(payload), "capacity_bytes": len(pixels) // 8},
    )


def steg_reveal(data: bytes, filename: str = "") -> FileResult:
    """Read a message hidden in a picture by :func:`steg_hide`.

    Args:
        data: Raw image bytes.
        filename: Original name (unused, kept for API symmetry).

    Returns:
        A :class:`FileResult` whose ``text`` is the hidden message.

    Raises:
        FileToolError: When the image carries no readable message.
    """
    image = open_image(data)
    try:
        pixels = image.convert("RGB").tobytes()
    finally:
        image.close()
    header_bits = STEG_HEADER_BYTES * 8
    if len(pixels) < header_bits:
        raise FileToolError("این تصویر پیام مخفی ندارد.")
    header = bytearray(STEG_HEADER_BYTES)
    for index in range(header_bits):
        header[index // 8] = (header[index // 8] << 1) | (pixels[index] & 1)
    length = int.from_bytes(bytes(header), "big")
    total = (STEG_HEADER_BYTES + length) * 8
    if length == 0 or total > len(pixels):
        raise FileToolError("پیام معتبری در این تصویر پیدا نشد.")
    payload = bytearray(length)
    for offset in range(header_bits, total):
        bit = pixels[offset] & 1
        position = offset - header_bits
        payload[position // 8] = (payload[position // 8] << 1) | bit
    try:
        message = bytes(payload).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FileToolError("پیام مخفی قابل خواندن نیست.") from exc
    return FileResult(
        text=message,
        summary=f"🕵️ پیام مخفی ({length} بایت) استخراج شد.",
        stats={"hidden_bytes": length},
    )

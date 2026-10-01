"""Offline file tools — **no AI and no network required**.

Every function is a pure local transformation. Optional third-party
dependencies (pypdf, python-docx, reportlab, pillow, pytesseract, pikepdf) are
imported lazily and reported through :class:`FileToolError` when missing.
"""

from __future__ import annotations

import io
import os
import re
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from .vision import should_try, transcribe_image


class FileToolError(Exception):
    """Raised when a file operation fails (bad input or missing dependency)."""


#: Largest file we accept, in bytes. Bale's own webhook limit is 50 MB, but
#: processing anything near that in-process is a memory hazard, so we refuse
#: early with a friendly message instead of dying mid-request.
MAX_FILE_SIZE = 20 * 1024 * 1024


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


def check_size(data: bytes, max_size: int = MAX_FILE_SIZE) -> int:
    """Validate a file's size before any processing happens.

    Args:
        data: Raw file bytes.
        max_size: Maximum accepted size in bytes.

    Returns:
        The file size in bytes.

    Raises:
        FileToolError: When the file is empty or larger than ``max_size``.
    """
    size = len(data)
    if size == 0:
        raise FileToolError("فایل خالی است.")
    if size > max_size:
        raise FileToolError(
            f"حجم فایل بیش از حد مجاز است "
            f"({human_size(size)} > {human_size(max_size)}).\n"
            "لطفاً فایل کوچک‌تری بفرستید یا آن را چند بخش کنید."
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
    """Extract text from PDF, Word or plain text based on the file type.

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
    if name.endswith(".docx") or data[:2] == b"PK":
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
    raise FileToolError("این نوع فایل پشتیبانی نمی‌شود. (PDF، Word یا TXT)")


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


def compress_text(text: str) -> bytes:
    """Compress a text with zlib so it can be sent back as a file."""
    return zlib.compress(text.encode("utf-8"), 9)


# ---------------------------------------------------------------------------
# Conversion / merge / split / compress / OCR
# ---------------------------------------------------------------------------

#: Supported ``/convert`` targets.
CONVERT_TARGETS = ("txt", "pdf", "docx", "md", "csv")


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
    raise FileToolError(f"فرمت مقصد پشتیبانی نمی‌شود. گزینه‌ها: {', '.join(CONVERT_TARGETS)}")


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
    writer = PdfWriter()
    total = 0
    for name, data in files:
        try:
            reader = PdfReader(io.BytesIO(data))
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


def split_pdf(data: bytes, every: int = 1) -> FileResult:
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
    data: bytes, max_image_dimension: int = 1200, jpeg_quality: int = 70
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
        names = _languages_on_disk()
        if not names:  # pragma: no cover - only on machines without tessdata
            try:
                import pytesseract

                names = list(pytesseract.get_languages(config=""))
            except Exception:
                names = []
        _TESSERACT_LANGS = [name for name in names if name and name != "osd"]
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
    """Run OCR on an image, trying several preprocessing variants.

    Phone photos of whiteboards and printed pages usually need contrast
    stretching and upscaling before Tesseract can read them, so each variant
    is tried and the best-scoring text is kept.

    Args:
        data: Image bytes.
        language: Tesseract language code (downgraded when not installed,
            see :func:`pick_ocr_language`).
        filename: Original file name (used for the vision MIME type).

    Returns:
        A :class:`FileResult` with the recognised text.

    Raises:
        FileToolError: If pytesseract/tesseract or Pillow is unavailable.
    """
    try:
        import pytesseract
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError(
            "برای OCR باید pytesseract و Pillow نصب باشند (راهنما: docs/INSTALL_OCR.md)."
        ) from exc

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
    return FileResult(
        text=best_text,
        summary=(f"🔍 متن تصویر استخراج شد — {len(best_text.split())} کلمه (روش: {method})"),
        stats={
            "words": len(best_text.split()),
            "variant": best_variant,
            "score": best_score,
            "source": source,
        },
    )

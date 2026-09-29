"""Offline file tools — **no AI and no network required**.

Every function is a pure local transformation. Optional third-party
dependencies (pypdf, python-docx, reportlab, pillow, pytesseract, pikepdf) are
imported lazily and reported through :class:`FileToolError` when missing.
"""

from __future__ import annotations

import io
import re
import zlib
from dataclasses import dataclass, field

from PIL import Image


class FileToolError(Exception):
    """Raised when a file operation fails (bad input or missing dependency)."""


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
        for encoding in ("utf-8", "utf-8-sig", "cp1256", "latin-1"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
    raise FileToolError("این نوع فایل پشتیبانی نمی‌شود. (PDF، Word یا TXT)")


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


def ocr_image(data: bytes, language: str = "fas+eng") -> FileResult:
    """Run OCR on an image with ``pytesseract`` (offline, needs tesseract binary).

    Args:
        data: Image bytes.
        language: Tesseract language code.

    Returns:
        A :class:`FileResult` with the recognised text.

    Raises:
        FileToolError: If pytesseract/tesseract or Pillow is unavailable.
    """
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - dependency missing
        raise FileToolError(
            "برای OCR باید pytesseract و Pillow نصب باشند (راهنما: docs/INSTALL_OCR.md)."
        ) from exc
    try:
        image = Image.open(io.BytesIO(data))
    except Exception as exc:
        raise FileToolError(f"خواندن تصویر ممکن نشد: {exc}") from exc
    try:
        text = pytesseract.image_to_string(image, lang=language)
    except Exception as exc:  # tesseract binary missing / language data missing
        raise FileToolError(
            f"موتور Tesseract در دسترس نیست: {exc} (راهنما: docs/INSTALL_OCR.md)"
        ) from exc
    text = text.strip()
    return FileResult(
        text=text,
        summary=f"🔍 متن تصویر استخراج شد — {len(text.split())} کلمه",
        stats={"words": len(text.split())},
    )

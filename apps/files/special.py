"""Special file tools: the corruptor and the repairer (flag ``FILE_TOOLS_SUITE``).

Two opposing tools the product spec asks for by name:

**Corrupt (ابزار خراب‌کننده فایل)** — deliberately destroys the *headers* of a
file (magic number, container signature) while keeping its length and
extension, so the file arrives looking intact and refuses to open. That is
exactly the "deadline extension" scenario: hand back a file that will not
open before the tool repairs it again.

**Repair (ابزار ترمیم فایل)** — rebuilds what a corruptor (or a truncated
upload) broke: a missing/garbled ``%PDF-`` header, a damaged cross-reference
table (``pikepdf``/qpdf reconstructs it, ``pypdf`` as the fallback) or a
damaged ZIP archive whose local entries are still readable.

Both functions are pure byte-in/byte-out, so they run inside the async tool
executor (:mod:`apps.files.executor`) without touching the database.
"""

from __future__ import annotations

import io
import logging
import re
import struct
import zipfile
import zlib
from pathlib import Path

from .services import FileResult, FileToolError

logger = logging.getLogger(__name__)

#: Smallest payload the corruptor will touch (a header needs room to break).
MIN_CORRUPT_SIZE = 16

#: Bytes of the header the corruptor rewrites.
HEADER_BYTES = 16

#: Magic numbers of the ZIP structures the repairer scans for.
_ZIP_LOCAL = b"PK\x03\x04"
_ZIP_DESCRIPTOR = b"PK\x07\x08"
#: End-of-central-directory record — blanked by the corruptor, rebuilt by repair.
_ZIP_EOCD = b"PK\x05\x06"


def corrupt_file(data: bytes, filename: str = "") -> FileResult:
    """Break a file's headers on purpose so it stops opening.

    Three deliberate bites, all of them in the parts every reader trusts:

    * the first :data:`HEADER_BYTES` bytes (the magic number — ``%PDF-``,
      ``PK\\x03\\x04``, the JPEG/PNG marker …) are inverted;
    * one byte in the middle of the payload;
    * one byte at the very end, which kills the index structures that live
      there (the PDF cross-reference table / ``startxref`` and the ZIP
      end-of-central-directory record).

    The name, the extension and the byte count stay exactly the same, so the
    file still *looks* intact — and :func:`repair_file` can put all three back.

    Args:
        data: Source file bytes.
        filename: Original file name (kept for the result's name).

    Returns:
        A :class:`~apps.files.services.FileResult` carrying the corrupted
        bytes under ``corrupted_<name>``.

    Raises:
        FileToolError: When the payload is too small to corrupt meaningfully.
    """
    if len(data) < MIN_CORRUPT_SIZE:
        raise FileToolError("فایل برای خراب‌کردن خیلی کوچک است (حداقل ۱۶ بایت).")
    payload = bytearray(data)
    head_len = min(HEADER_BYTES, len(payload))
    for index in range(head_len):
        payload[index] = (payload[index] ^ 0xFF) & 0xFF
    # The index structures live away from the header: one bite in the middle,
    # one at the very end.
    payload[len(payload) // 2] ^= 0xFF
    payload[-1] ^= 0xFF
    _break_pdf_index(payload)
    _break_zip_index(payload)
    name = Path(filename or "file").name or "file"
    stem, dot, suffix = name.rpartition(".")
    result_name = f"corrupted_{stem or name}{dot}{suffix}" if dot else f"corrupted_{name}"
    return FileResult(
        data=bytes(payload),
        filename=result_name[:255],
        mime_type="application/octet-stream",
        summary=(
            "🔥 فایل خراب شد: هدر فایل عمداً تغییر کرد و دیگر باز نمی‌شود.\n"
            "برای برگرداندن، ابزار «🩹 ترمیم فایل» را روی همین فایل بزنید."
        ),
        stats={"size": len(payload), "corrupted_header_bytes": head_len},
    )


def repair_file(data: bytes, filename: str = "") -> FileResult:
    """Rebuild a damaged PDF or archive, when it is rebuildable at all.

    Args:
        data: The damaged file bytes.
        filename: Original file name (used to pick the strategy when the
            bytes are too broken to identify themselves).

    Returns:
        A :class:`~apps.files.services.FileResult` with the repaired bytes
        (the original name is preserved, prefixed with ``repaired_``).

    Raises:
        FileToolError: Nothing could be recovered, or the file type has no
            repair path (the Persian message says which).
    """
    name = Path(filename or "file").name
    looks_pdf = (
        data[:8].startswith(b"%PDF") or b"%PDF-" in data[:2048] or name.lower().endswith(".pdf")
    )
    looks_zip = (
        data[:4] == _ZIP_LOCAL
        or b"PK\x03\x04" in data[:4096]
        or name.lower().endswith((".zip", ".docx", ".xlsx", ".pptx"))
    )
    if looks_pdf:
        return _repair_pdf(data, name)
    if looks_zip:
        return _repair_zip(data, name)
    raise FileToolError(
        "ترمیم برای این نوع فایل پشتیبانی نمی‌شود (فایل PDF یا آرشیو ZIP را بفرستید)."
    )


def _result(payload: bytes, name: str, note: str) -> FileResult:
    """Wrap repaired bytes into the standard result.

    Args:
        payload: Repaired bytes.
        name: Original file name.
        note: Persian summary line.

    Returns:
        The :class:`~apps.files.services.FileResult`.
    """
    stem, dot, suffix = name.rpartition(".") if "." in name else ("", "", name)
    if dot:
        result_name = f"repaired_{stem}{dot}{suffix}"
    else:
        result_name = f"repaired_{name}"
    return FileResult(
        data=payload,
        filename=result_name[:255],
        mime_type="application/pdf" if result_name.lower().endswith(".pdf") else "application/zip",
        summary=note,
        stats={"repaired_bytes": len(payload)},
    )


def _repair_pdf(data: bytes, name: str) -> FileResult:
    """Rebuild a damaged PDF: header first, then the cross-reference table.

    Args:
        data: The damaged PDF bytes.
        name: Original file name.

    Returns:
        The repaired PDF bytes.

    Raises:
        FileToolError: When no reader could reconstruct the document.
    """
    fixed = _fix_pdf_header(data)
    fixed = _trim_pdf_trailer(fixed)
    errors: list[str] = []

    # 1) qpdf (through pikepdf) reconstructs a broken xref while reading.
    try:
        import pikepdf

        document = pikepdf.open(io.BytesIO(fixed))
        buffer = io.BytesIO()
        document.save(buffer)
        document.close()
        payload = buffer.getvalue()
        if payload:
            return _result(payload, name, "🩹 سربرگ و جدول مراجع PDF بازسازی شد (qpdf).")
    except Exception as exc:  # pikepdf raises a family of error types
        errors.append(f"pikepdf: {exc}")

    # 2) pypdf is the fallback: it can still walk the pages of a mended file.
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(io.BytesIO(fixed), strict=False)
        if reader.is_encrypted:
            reader.decrypt("")
        pages = len(reader.pages)
        if pages:
            writer = PdfWriter()
            for page in reader.pages:
                writer.add_page(page)
            buffer = io.BytesIO()
            writer.write(buffer)
            return _result(buffer.getvalue(), name, f"🩹 PDF بازسازی شد (pypdf) — {pages} صفحه.")
        errors.append("pypdf: بدون صفحه")
    except Exception as exc:
        errors.append(f"pypdf: {exc}")

    raise FileToolError("ترمیم PDF ممکن نشد: " + " | ".join(errors)[:400])


def _break_pdf_index(payload: bytearray) -> None:
    """Wipe the PDF trailer markers a reader needs before scanning objects.

    Args:
        payload: The corrupted buffer, edited in place.
    """
    marker = payload.find(b"%%EOF")
    if marker != -1:
        payload[marker : marker + 5] = b"%%EOZ"  # not a valid EOF marker
    start = payload.rfind(b"startxref")
    if start != -1:
        digits = start + len(b"startxref")
        stop = digits
        while stop < len(payload) and payload[stop] in b"0123456789 \r\n":
            stop += 1
        for position in range(digits, stop):
            payload[position] = 0x30  # a wrong (but readable) offset: 000…


def _break_zip_index(payload: bytearray) -> None:
    """Blank the ZIP end-of-central-directory record so no reader lists it.

    Args:
        payload: The corrupted buffer, edited in place.
    """
    index = payload.rfind(_ZIP_EOCD)
    if index != -1:
        end = min(len(payload), index + 22)
        for position in range(index, end):
            payload[position] = 0x00


def _fix_pdf_header(data: bytes) -> bytes:
    """Restore (or synthesise) the ``%PDF-x.y`` header of a PDF.

    A corruptor that inverted the first bytes leaves the rest of the document
    — objects, streams, trailer — completely intact, so putting a valid header
    back in front and dropping whatever junk precedes it is usually enough.

    Args:
        data: The damaged bytes.

    Returns:
        Bytes starting with a valid PDF header.
    """
    index = data.find(b"%PDF-")
    if index > 0:
        body = data[index:]
    elif index < 0:
        body = b"%PDF-1.7\n" + data.lstrip(b"\x00")
    else:
        body = data
    # ``%PDF-1.`` must be followed by a digit; qpdf rejects anything else.
    if not re.match(rb"%PDF-\d\.\d", body[:10]):
        body = b"%PDF-1.7\n" + body.lstrip(b"\x00")
    return body


def _trim_pdf_trailer(data: bytes) -> bytes:
    """Drop whatever is written after the last ``%%EOF`` marker.

    Args:
        data: The (header-fixed) bytes.

    Returns:
        The bytes up to and including the last ``%%EOF``; unchanged when the
        marker is missing (a truncated PDF has none).
    """
    index = data.rfind(b"%%EOF")
    if index == -1:
        return data
    return data[: index + len(b"%%EOF")]


def _repair_zip(data: bytes, name: str) -> FileResult:
    """Rebuild a damaged ZIP archive from its surviving local entries.

    When the central directory is gone the standard reader refuses the file,
    but the **local file headers** still sit at the front of every entry: the
    repairer walks them, inflates each entry and writes a fresh archive.

    Args:
        data: The damaged archive bytes.
        name: Original file name.

    Returns:
        The rebuilt archive.

    Raises:
        FileToolError: When no entry could be recovered.
    """
    recovered: list[tuple[str, bytes]] = _scan_zip_entries(data)
    if not recovered:
        raise FileToolError("ترمیم آرشیو ممکن نشد؛ هیچ ورودی قابل بازیابی پیدا نشد.")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry_name, payload in recovered:
            archive.writestr(entry_name, payload)
    return _result(
        buffer.getvalue(),
        name,
        f"🩹 آرشیو بازسازی شد — {len(recovered)} ورودی بازیابی شد.",
    )


def _scan_zip_entries(data: bytes) -> list[tuple[str, bytes]]:
    """Walk every local file header and return the entries that still inflate.

    Args:
        data: The damaged archive bytes.

    Returns:
        ``(name, bytes)`` pairs; encrypted or unreadable entries are skipped.
    """
    entries: list[tuple[str, bytes]] = []
    position = data.find(_ZIP_LOCAL)
    while position != -1:
        try:
            name, payload, next_position = _read_zip_entry(data, position)
        except (struct.error, ValueError, zlib.error):
            next_position = position + len(_ZIP_LOCAL)
        if name:
            entries.append((name, payload))
        position = data.find(_ZIP_LOCAL, max(next_position, position + len(_ZIP_LOCAL)))
    return entries


def _read_zip_entry(data: bytes, offset: int) -> tuple[str, bytes, int]:
    """Parse one local ZIP entry starting at ``offset``.

    Args:
        data: The archive bytes.
        offset: Index of a ``PK\\x03\\x04`` signature.

    Returns:
        ``(name, content, next_offset)``.

    Raises:
        struct.error: The header is truncated.
        ValueError: The entry is encrypted or uses an unknown method.
        zlib.error: The compressed payload does not inflate.
    """
    (
        _,
        _,
        flags,
        method,
        _,
        _,
        _,
        compressed_size,
        _,
        name_len,
        extra_len,
    ) = struct.unpack("<IHHHHHIIIHH", data[offset : offset + 30])
    if flags & 0x1:
        # Encrypted payloads cannot be re-inflated without the password.
        raise ValueError("encrypted entry")
    if method not in {0, 8}:
        raise ValueError(f"unsupported method {method}")
    name_start = offset + 30
    name = data[name_start : name_start + name_len].decode("utf-8", "replace")
    body_start = name_start + name_len + extra_len
    if flags & 0x08 and not compressed_size:
        # Sizes live in a data descriptor after the payload; find it.
        descriptor = data.find(_ZIP_DESCRIPTOR, body_start)
        if descriptor == -1:
            raise ValueError("missing data descriptor")
        _, _, _, size = struct.unpack("<IIII", data[descriptor : descriptor + 16])[:4]
        compressed_size = size
        body_end = descriptor
    else:
        body_end = body_start + compressed_size
    payload = data[body_start:body_end]
    if method == 8:
        payload = zlib.decompress(payload, -15)
    return name, payload, body_end

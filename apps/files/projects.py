"""Project & document utilities for the file suite.

Four practical operations that do not fit the classic PDF/image pipeline:

* :func:`extract_to_txt` — Persian-safe text extraction that always produces a
  downloadable ``.txt`` (a chat preview alone gets truncated and breaks RTL
  layout);
* :func:`extract_pdf_images` — pull the embedded images out of a PDF;
* :func:`zip_files` / :func:`unzip_archive` — pack or unpack a ZIP;
* :func:`make_project_zip` — a project folder with a README and a ``.gitignore``;
* :func:`batch_rename` — deterministic batch renaming with a template.

Everything here is pure standard library apart from the optional PDF/image
libraries, and every Persian payload is written as UTF-8 with a BOM so Persian
text opens correctly in Windows Notepad and Excel.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .services import FileResult

#: UTF-8 BOM: Windows Notepad/Excel render Persian correctly only with it.
UTF8_BOM = b"\xef\xbb\xbf"

#: Persian digits, for a template like ``invoice_{n}``.
_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

#: Characters not allowed in a Windows filename.
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe(name: str) -> str:
    """Return a filesystem-safe fragment for a Persian/Unicode name.

    Args:
        name: Raw fragment.

    Returns:
        The fragment with unsafe characters replaced and the extension kept.
    """
    cleaned = _UNSAFE.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:120] or "file"


def _add_bom(text: str) -> bytes:
    """Encode Persian text as UTF-8 **with** a BOM.

    Args:
        text: The text to encode.

    Returns:
        BOM-prefixed UTF-8 bytes.
    """
    return UTF8_BOM + text.encode("utf-8")


def extract_to_txt(text: str, filename: str = "") -> bytes:
    """Wrap extracted text into a BOM-prefixed ``.txt`` payload.

    A Persian document pasted straight into Telegram is unreadable: the message
    gets truncated, the RTL layout fights the chat UI and Persian punctuation
    drifts. Handing back a ``.txt`` sidesteps all three while the chat keeps a
    short preview.

    Args:
        text: The extracted text.
        filename: Source file name; the stem names the output.

    Returns:
        UTF-8 bytes with a BOM, ready to be sent as a document.
    """
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    header = (
        "منبع: "
        + (filename or "—")
        + "\n"
        + "تاریخ استخراج: "
        + datetime.now().strftime("%Y-%m-%d %H:%M")
        + "\n"
        + "کدگذاری: UTF-8 (BOM)\n"
        + "تعداد خطوط: "
        + str(len(body.splitlines()))
        + "\n"
        + "─" * 32
        + "\n\n"
    )
    return _add_bom(header + body + "\n")


def Path_stem(filename: str) -> str:
    """Return a file name without its directory and extension.

    Args:
        filename: Raw file name.

    Returns:
        The stem (may be empty).
    """
    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base else base


def txt_result(text: str, filename: str) -> FileResult:
    """Build the ``FileResult`` for a text extraction.

    Args:
        text: The extracted text.
        filename: Source file name.

    Returns:
        A :class:`~apps.files.services.FileResult` carrying the ``.txt``
        payload plus a short chat preview.
    """
    from .services import FileResult

    words = len(text.split())
    lines = text.count("\n") + 1 if text else 0
    preview = text.strip()[:400] or "متنی استخراج نشد."
    if len(text.strip()) > 400:
        preview += " …"
    # ``text`` keeps the **full** extraction (the download, the cache and the
    # downstream text tools all consume it); ``summary`` is the compact card
    # the chat renders.
    return FileResult(
        text=text,
        data=extract_to_txt(text, filename),
        filename=f"{Path_stem(filename) or 'text'}.txt",
        mime_type="text/plain",
        summary=(
            f"📄 متن استخراج شد — {words:,} کلمه\n"
            f"📄 فایل: {filename}\n"
            f"📏 خطوط: {lines:,}\n"
            f"🔡 کاراکترها: {len(text):,}\n\n"
            f"── پیش‌نمایش ──\n{preview}\n\n"
            f"متن کامل به‌صورت فایل .txt (UTF-8) ارسال شد."
        ),
        stats={"words": words, "lines": lines, "characters": len(text)},
    )


def extract_pdf_images(data: bytes, filename: str = "") -> FileResult:
    """Extract every embedded image of a PDF into one ZIP.

    The **detected** type is checked first: handing a JPEG/PNG to a PDF parser
    produced the useless «Stream has ended unexpectedly». An image has no
    embedded images to unpack, so it is answered with the conversion the user
    actually wants (the image wrapped into a PDF) instead of a parser error.

    Args:
        data: Source bytes.
        filename: Source file name.

    Returns:
        A ``FileResult`` — the ZIP for a real PDF, or the PDF produced from an
        image that was sent here by mistake.

    Raises:
        FileToolError: When the file is neither a PDF nor an image, or a PDF
            holds no extractable image.
    """
    from .services import FileResult, FileToolError, detect_file_type, image_to_pdf

    kind = detect_file_type(data, filename)
    if kind != "pdf":
        if kind in {"jpg", "png", "webp", "bmp", "gif", "heic", "heif", "tif", "tiff"}:
            # A user who sent a photo here wants it as a PDF.
            return image_to_pdf(data, filename)
        raise FileToolError(
            f"استخراج تصاویر فقط برای فایل PDF است (فایل ارسالی: {kind or 'نامشخص'})."
        )

    stem = Path_stem(filename) or "pdf"
    buffer = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for info in _iter_pdf_images(data):
            archive.writestr(f"{stem}_images/{info['name']}", info["data"])
            count += 1
    if count == 0:
        raise FileToolError("تصویری در این PDF یافت نشد (شاید PDF فقط متن دارد).")

    return FileResult(
        text=(
            f"🖼️ استخراج تصاویر انجام شد\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"📄 فایل: {filename}\n"
            f"🖼️ تعداد تصاویر: {count}\n\n"
            f"همه تصاویر در یک فایل ZIP ارسال شد."
        ),
        data=buffer.getvalue(),
        filename=f"{stem}_images.zip",
        mime_type="application/zip",
        summary=f"🖼️ {count} تصویر استخراج شد.",
        stats={"images": count},
    )


def _iter_pdf_images(data: bytes) -> list[dict]:
    """Return the embedded images of a PDF as ``{"name", "data"}`` dicts."""
    out: list[dict] = []
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        for page_no, page in enumerate(reader.pages, start=1):
            for image_no, image in enumerate(getattr(page, "images", []) or [], start=1):
                blob = getattr(image, "data", None)
                if not blob:
                    continue
                name = getattr(image, "name", "") or f"page{page_no}_{image_no}"
                ext = str(name).rsplit(".", 1)[-1].lower() if "." in str(name) else "png"
                if ext not in {"png", "jpg", "jpeg", "gif", "bmp", "webp", "tiff", "tif"}:
                    ext = "png"
                out.append({"name": f"page{page_no:03d}_{image_no:02d}.{ext}", "data": blob})
    except Exception as exc:  # pragma: no cover - malformed PDF
        raise _tool_error(f"خواندن تصاویر PDF ممکن نشد: {exc}") from exc
    return out


def _tool_error(message: str):
    """Return a ``FileToolError`` (imported lazily to avoid a cycle)."""
    from .services import FileToolError

    return FileToolError(message)


def zip_files(files: list[tuple[str, bytes]], archive_name: str = "archive.zip") -> FileResult:
    """Pack files into a ZIP.

    Args:
        files: ``(name, bytes)`` pairs.
        archive_name: Desired archive name.

    Returns:
        A ``FileResult`` carrying the ZIP.
    """
    from .services import FileResult

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in files:
            archive.writestr(_safe(name), blob)
    stem = Path_stem(archive_name) or "archive"
    return FileResult(
        text=f"🗜️ آرشیو ساخته شد — {len(files)} فایل داخل آن قرار گرفت.",
        data=buffer.getvalue(),
        filename=f"{_safe(stem)}.zip",
        mime_type="application/zip",
        summary=f"🗜️ {len(files)} فایل فشرده شد.",
        stats={"files": len(files)},
    )


def unzip_archive(data: bytes, filename: str = "") -> FileResult:
    """Extract every member of a ZIP.

    Args:
        data: ZIP bytes.
        filename: Source archive name.

    Returns:
        A ``FileResult`` carrying the extracted files. If there is only one
        file, it is returned directly. If there are multiple files, they are
        returned as a list in ``stats['files']`` and the delivery layer
        handles them individually or as a ZIP fallback.

    Raises:
        FileToolError: When the archive cannot be opened.
    """
    from .services import FileResult, FileToolError

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [
                (info.filename, archive.read(info.filename))
                for info in archive.infolist()
                if not info.is_dir()
            ]
    except zipfile.BadZipFile as exc:
        raise FileToolError("این فایل یک آرشیو ZIP معتبر نیست.") from exc

    if not members:
        return FileResult(
            text="📂 آرشیو خالی است.",
            summary="📂 آرشیو خالی است.",
            stats={"files": []},
        )

    # Single file: return it directly
    if len(members) == 1:
        name, blob = members[0]
        return FileResult(
            text=f"📂 استخراج آرشیو انجام شد\n━━━━━━━━━━━━━━━━━\n🗜️ فایل: {filename}\n📄 تعداد فایل‌ها: 1\n\nفایل استخراج‌شده ارسال شد.",
            data=blob,
            filename=name,
            mime_type="application/octet-stream",
            summary="📂 1 فایل استخراج شد.",
            stats={"files": [(name, blob)]},
        )

    # Multiple files: return as list for delivery layer to handle
    return FileResult(
        text=(
            f"📂 استخراج آرشیو انجام شد\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"🗜️ فایل: {filename}\n"
            f"📄 تعداد فایل‌ها: {len(members)}\n"
            f"📦 حجم باز شده: {sum(len(b) for _n, b in members):,} بایت\n\n"
            f"فایل‌های استخراج‌شده ارسال شد."
        ),
        summary=f"📂 {len(members)} فایل استخراج شد.",
        stats={"files": members},
    )


#: ``.gitignore`` shipped inside every generated project.
GITIGNORE = """# Python
__pycache__/
*.py[cod]
.venv/
venv/

# Environment / secrets
.env
.env.*
!.env.example

# Build output
build/
dist/
*.egg-info/

# Editors & OS
.vscode/
.idea/
.DS_Store
Thumbs.db
"""

#: README template (Persian) for a generated project folder.
README = """# {title}

{description}

## ساختار پروژه

```
{title}/
├── README.md          ← همین فایل
├── .gitignore         ← فایل‌های موقتی و اسرار
├── src/               ← کد اصلی
└── docs/              ← مستندات
```

## شروع سریع

۱. یک محیط مجازی بسازید: `python -m venv .venv`
۲. وابستگی‌ها را نصب کنید: `pip install -r requirements.txt`
۳. کد را اجرا کنید.

## نکات

- هیچ‌گاه `.env` را commit نکنید (در `.gitignore` هست).
- برای هر تغییر یک شاخه بسازید و با `git pull` همگام شوید.
"""


def make_project_zip(title: str = "پروژه", description: str = "") -> FileResult:
    """Build a ready-to-use project folder as a ZIP.

    Args:
        title: Project/folder name.
        description: One line describing the project.

    Returns:
        A ``FileResult`` carrying ``<title>.zip`` with README, ``.gitignore``,
        ``requirements.txt``, an empty ``src/`` and an empty ``docs/``.
    """
    from .services import FileResult

    safe_title = _safe(title) or "project"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            f"{safe_title}/README.md",
            _add_bom(README.format(title=title, description=description or "—")),
        )
        archive.writestr(f"{safe_title}/.gitignore", GITIGNORE)
        archive.writestr(f"{safe_title}/requirements.txt", "# هر وابستگی را اینجا بنویسید\n")
        archive.writestr(f"{safe_title}/src/.gitkeep", "")
        archive.writestr(f"{safe_title}/docs/.gitkeep", "")
    return FileResult(
        text=(
            f"📁 پروژه آماده ساخته شد\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"📂 نام پروژه: {title}\n"
            f"🗂 محتویات: README.md، .gitignore، requirements.txt، src/، docs/\n\n"
            f"فایل ZIP پروژه ارسال شد."
        ),
        data=buffer.getvalue(),
        filename=f"{safe_title}.zip",
        mime_type="application/zip",
        summary="📁 پوشه پروژه + README و .gitignore ساخته شد.",
        stats={"files": 5},
    )


def batch_rename(files: list[tuple[str, bytes]], template: str = "{stem}_{n}") -> FileResult:
    """Rename files in bulk with a deterministic template.

    ``{stem}`` is the original name without its extension, ``{n}`` is a
    zero-padded counter (1, 2, 3 …) and ``{ext}`` the original extension.

    Args:
        files: ``(name, bytes)`` pairs to rename.
        template: The naming template.

    Returns:
        A ``FileResult`` carrying a ZIP of the renamed files plus the old → new
        mapping so the user can verify it.
    """
    from .services import FileResult

    if not files:
        raise _tool_error("فایلی برای تغییر نام وجود ندارد.")

    width = max(2, len(str(len(files))))
    renamed: list[tuple[str, bytes]] = []
    mapping: list[str] = []
    for index, (name, blob) in enumerate(files, start=1):
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        new_name = (
            template.replace("{stem}", Path_stem(name) or "file")
            .replace("{n}", str(index).zfill(width))
            .replace("{ext}", ext)
        )
        if ext and not new_name.endswith(f".{ext}"):
            new_name = f"{new_name}.{ext}"
        renamed.append((_safe(new_name), blob))
        mapping.append(f"{name}  ←  {new_name}")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in renamed:
            archive.writestr(name, blob)
        archive.writestr("_rename_map.txt", _add_bom("\n".join(mapping)))

    return FileResult(
        text=(
            f"🏷️ تغییر نام دسته‌جمعی انجام شد\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"📄 تعداد فایل‌ها: {len(renamed)}\n"
            f"📐 الگو: {template}\n\n" + "\n".join(mapping[:20])
        ),
        data=buffer.getvalue(),
        filename="renamed_files.zip",
        mime_type="application/zip",
        summary=f"🏷️ {len(renamed)} فایل تغییر نام داد.",
        stats={"files": len(renamed)},
    )


def persian_digits(text: str) -> str:
    """Convert ASCII digits to Persian ones (cosmetic helper).

    Args:
        text: Source text.

    Returns:
        The same text with ``0-9`` rendered as ``۰-۹``.
    """
    return (text or "").translate(_PERSIAN_DIGITS)


__all__ = [
    "GITIGNORE",
    "README",
    "UTF8_BOM",
    "batch_rename",
    "extract_pdf_images",
    "extract_to_txt",
    "make_project_zip",
    "persian_digits",
    "txt_result",
    "unzip_archive",
    "zip_files",
]

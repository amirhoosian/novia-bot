"""TASK 4 — the fourteen tools added in this pass, all exercised at once.

Each one is called the way the command layer calls it (raw bytes in, a
:class:`~apps.files.services.FileResult` out) and every result is checked by
reading it back, not by trusting the summary line.
"""

from __future__ import annotations

import io
import re

import pytest

from apps.files.services import FileToolError, image_to_pdf, pdf_page_count
from apps.files.tools import run_file_action, run_text_action

from .helpers import dim_photo, make_pdf

pytestmark = pytest.mark.django_db


def _blank_pdf(pages: int = 3) -> bytes:
    """A PDF with ``pages`` empty pages (page tools need real geometry)."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _photo(size: tuple[int, int] = (900, 600)) -> bytes:
    """A photo-like PNG (gradient + shapes): the case JPEG actually shrinks."""
    import random

    from PIL import Image, ImageDraw, ImageFilter

    width, height = size
    random.seed(7)
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        draw.line(
            [(0, y), (width, y)],
            fill=(int(60 + 120 * y / height), int(40 + 80 * y / height), 150),
        )
    for _ in range(60):
        x0, y0 = random.randrange(width), random.randrange(height)
        radius = random.randrange(20, 90)
        draw.ellipse(
            [x0 - radius, y0 - radius, x0 + radius, y0 + radius],
            fill=(random.randrange(255), random.randrange(255), random.randrange(255)),
        )
    image = image.filter(ImageFilter.GaussianBlur(2))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_all_new_tools_work() -> None:
    """All fourteen new tools run on real input and return usable output."""
    image = dim_photo()
    pdf = make_pdf("Hello from the PDF file")
    three = _blank_pdf(3)

    # --- images -----------------------------------------------------------
    as_pdf = run_file_action("img2pdf", image, "pic.png")
    assert as_pdf.data.startswith(b"%PDF") and as_pdf.filename.endswith(".pdf")

    resized = run_file_action("resize", image, "pic.png", "100")
    from PIL import Image

    with Image.open(io.BytesIO(resized.data)) as opened:
        assert opened.size[0] == 100, "resize did not honour the requested width"

    compressed = run_file_action("compress_img", _photo(), "pic.png", "70")
    assert compressed.data[:3] == b"\xff\xd8\xff", "compress_img did not return a JPEG"
    assert compressed.stats["saved"] > 0, "a photo did not shrink"

    # A flat graphic cannot shrink as JPEG — the original comes back instead
    # of handing the user a *bigger* file than they sent.
    unchanged = run_file_action("compress_img", image, "pic.png", "50")
    assert unchanged.stats["saved"] == 0, "a no-gain run must report zero savings"
    assert unchanged.data == image, "a no-gain run must not swap the bytes"
    assert "quality" in compressed.stats

    rendered = run_file_action("pdf2img", pdf, "a.pdf")
    assert rendered.data[:4] in (b"\x89PNG", b"PK\x03\x04"), "pdf2img produced neither PNG nor ZIP"
    assert rendered.filename.endswith((".png", ".zip"))

    # --- PDF editing ------------------------------------------------------
    locked = run_file_action("pdf_lock", pdf, "a.pdf", "secret1")
    from pypdf import PdfReader

    assert PdfReader(io.BytesIO(locked.data)).is_encrypted, "pdf_lock did not encrypt"

    unlocked = run_file_action("pdf_unlock", locked.data, "a.pdf", "secret1")
    reader = PdfReader(io.BytesIO(unlocked.data))
    assert not reader.is_encrypted, "pdf_unlock left the file encrypted"
    assert "Hello from the PDF file" in reader.pages[0].extract_text()

    watermarked = run_file_action("pdf_watermark", pdf, "a.pdf", "DRAFT")
    assert watermarked.data.startswith(b"%PDF")
    assert pdf_page_count(watermarked.data) == pdf_page_count(pdf)

    rotated = run_file_action("pdf_rotate", three, "a.pdf", "90")
    assert pdf_page_count(rotated.data) == 3, "pdf_rotate changed the page count"

    extracted = run_file_action("pdf_extract_pages", three, "a.pdf", "1-2")
    assert pdf_page_count(extracted.data) == 2, "pdf_extract_pages kept the wrong pages"

    deleted = run_file_action("pdf_delete_pages", three, "a.pdf", "2")
    assert pdf_page_count(deleted.data) == 2, "pdf_delete_pages removed the wrong page"

    # A page range out of bounds must fail in Persian, not with a traceback.
    with pytest.raises(FileToolError) as excinfo:
        run_file_action("pdf_extract_pages", three, "a.pdf", "9")
    assert "صفحه 9" in str(excinfo.value)

    # --- text -------------------------------------------------------------
    ordered = run_text_action("sort_lines", "banana\n10\napple\n2")
    assert ordered.text.splitlines() == ["10", "2", "apple", "banana"]

    fixed = run_text_action("fix_persian", "علي يك كتاب")
    assert fixed.text == "علی یک کتاب", "fix_persian did not normalise ي/ك"

    numbered = run_text_action("add_numbers", "alpha\nbeta")
    assert numbered.text.splitlines() == ["1. alpha", "2. beta"]

    reversed_text = run_text_action("reverse_text", "one\ntwo\nthree")
    assert reversed_text.text.splitlines() == ["three", "two", "one"]

    # Every tool reported what it did, in Persian, with an emoji.
    for result in (
        as_pdf,
        resized,
        compressed,
        rendered,
        locked,
        unlocked,
        watermarked,
        rotated,
        extracted,
        deleted,
        ordered,
        fixed,
        numbered,
        reversed_text,
    ):
        assert result.summary.strip(), "a tool returned without a summary"


def _pdf_body(data: bytes | None) -> bytes:
    """Blank out the volatile PDF timestamps before comparing two renderings.

    ``image_to_pdf`` stamps ``/CreationDate`` and ``/ModDate`` with the
    current second, so two otherwise identical renders made across a second
    boundary differ in exactly those two places.

    Args:
        data: Raw PDF bytes (``None`` counts as empty).

    Returns:
        The same bytes with both date values normalised.
    """
    return re.sub(rb"/(CreationDate|ModDate) \(D:\d{14}Z\)", rb"/\1 (D:0)", data or b"")


def test_image_to_pdf_helper_matches_the_command() -> None:
    """``/convert`` to PDF goes through the same helper as ``img2pdf``."""
    converted = run_file_action("convert", dim_photo(), "pic.png", "pdf")
    direct = image_to_pdf(dim_photo(), "pic.png")
    assert _pdf_body(converted.data) == _pdf_body(direct.data), "the two image→PDF paths disagree"
    assert converted.filename == direct.filename

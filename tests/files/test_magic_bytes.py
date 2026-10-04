"""TASK 5 — a file's type comes from its bytes, never from its name.

Users rename files, platforms strip extensions and Bale happily hands a
``.pdf`` that is really a JPG. The signature decides; the extension is only
consulted when the payload says nothing at all.

Every OOXML file (Word / Excel / PowerPoint) is a zip, so a ``PK\\x03\\x04``
header only says "archive": the detector opens it and looks at the entries
before naming the type.
"""

from __future__ import annotations

import hashlib
import io
import zipfile

from django.core.cache import cache

from apps.files.services import detect_file_type, file_group, file_type_label

#: One sample per signature handled by the detector.
SIGNATURES = {
    b"%PDF-1.7\n1 0 obj\nrest": "pdf",
    b"\xff\xd8\xff\xe0\x00\x10JFIFrest": "jpg",
    b"\x89PNG\r\n\x1a\nrest": "png",
    b"RIFF$\x00\x00\x00WEBPVP8 ": "webp",
    b"RIFF$\x00\x00\x00WAVEfmt ": "wav",
    b"OggS\x00\x02\x00\x00\x00rest": "ogg",
    b"ID3\x03\x00\x00\x00\x00\x00\x00rest": "mp3",
    b"GIF89a\x01\x00\x01\x00rest": "gif",
    b"BM6\x00\x00\x00rest": "bmp",
}


def _zip_with(*names: str) -> bytes:
    """Build a real zip archive carrying the given entry names.

    Args:
        names: Entry names inside the archive.

    Returns:
        The archive bytes.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return buffer.getvalue()


def test_zip_containers_are_told_apart_by_their_entries() -> None:
    """``PK`` only means "archive"; Word/Excel/PowerPoint need the entry list."""
    assert detect_file_type(_zip_with("word/document.xml")) == "docx"
    assert detect_file_type(_zip_with("xl/workbook.xml")) == "xlsx"
    assert detect_file_type(_zip_with("ppt/presentation.xml")) == "pptx"
    assert detect_file_type(_zip_with("hello.txt")) == "zip"
    # A zip too damaged to open still answers docx (the pre-suite default),
    # never a crash.
    assert detect_file_type(b"PK\x03\x04\x14\x00rest") == "docx"


def test_detect_file_type_by_magic_bytes() -> None:
    """Every known signature wins over everything else about the file."""
    for payload, expected in SIGNATURES.items():
        assert detect_file_type(payload) == expected, f"misread {payload[:8]!r}"

    # Plain text has no signature: decoded cleanly, almost no control bytes.
    assert detect_file_type("سلام دنیا\nاین متن است\n".encode()) == "txt"
    assert detect_file_type("just ascii\n".encode("ascii")) == "txt"
    # Binary junk with no signature and no useful extension stays unknown.
    control = bytes(range(8)) * 4
    assert detect_file_type(control, "mystery.bin") == "unknown"
    assert detect_file_type(b"", "x.pdf") == "unknown"


def test_magic_bytes_beat_the_extension() -> None:
    """A renamed file is still what its bytes say it is."""
    assert detect_file_type(b"%PDF-1.4\nrest", "renamed.txt") == "pdf"
    assert detect_file_type(b"\xff\xd8\xff\xe0\x00\x10JFIFrest", "photo.pdf") == "jpg"
    # The extension is consulted only when no signature matched (a NUL byte
    # makes sure the payload cannot pass for text either).
    opaque = b"%%%%\x00nonsense"
    assert detect_file_type(opaque, "notes.md") == "txt"
    assert detect_file_type(opaque, "notes.xyz") == "unknown"


def test_detect_file_type_reads_a_path(tmp_path) -> None:
    """A path is accepted too — the tools that already have a file use it."""
    target = tmp_path / "upload.pdf"
    target.write_bytes(b"%PDF-1.7\n1 0 obj\n")
    assert detect_file_type(target) == "pdf"


def test_magic_byte_type_is_cached_for_an_hour() -> None:
    """The signature result is stored, so repeats skip the sniffing entirely."""
    payload = b"%PDF-1.7\n1 0 obj\nrest"
    cache.delete("files:type:" + hashlib.sha256(payload[:64]).hexdigest())
    assert detect_file_type(payload) == "pdf"
    key = "files:type:" + hashlib.sha256(payload[:64]).hexdigest()
    assert cache.get(key) == "pdf", "the magic-byte type was not cached"


def test_file_group_folds_images_together() -> None:
    """Every image type feeds one picker group, and labels stay readable."""
    for kind in ("jpg", "png", "gif", "webp", "bmp", "heic"):
        assert file_group(kind) == "img"
    assert file_group("pdf") == "pdf"
    assert file_group("txt") == "txt"
    assert file_group("xlsx") == "xlsx"
    assert file_group("pptx") == "pptx"
    for kind in ("mp3", "ogg", "wav"):
        assert file_group(kind) == "audio"
    assert file_group("zip") == "unknown"
    assert file_type_label("png") == "عکس PNG"
    assert file_type_label("heic") == "عکس HEIC"
    assert file_type_label("mp3") == "صدای MP3"
    assert file_type_label("pdf") == "PDF"
    assert file_type_label("xyz") == "نامشخص"

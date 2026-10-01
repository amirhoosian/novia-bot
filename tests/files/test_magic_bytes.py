"""TASK 5 — a file's type comes from its bytes, never from its name.

Users rename files, platforms strip extensions and Bale happily hands a
``.pdf`` that is really a JPG. The signature decides; the extension is only
consulted when the payload says nothing at all.
"""

from __future__ import annotations

import hashlib

from django.core.cache import cache

from apps.files.services import detect_file_type, file_group, file_type_label

#: One sample per signature handled by the detector.
SIGNATURES = {
    b"%PDF-1.7\n1 0 obj\nrest": "pdf",
    b"PK\x03\x04\x14\x00rest": "docx",
    b"\xff\xd8\xff\xe0\x00\x10JFIFrest": "jpg",
    b"\x89PNG\r\n\x1a\nrest": "png",
    b"RIFF$\x00\x00\x00WEBPVP8 ": "webp",
    b"GIF89a\x01\x00\x01\x00rest": "gif",
    b"BM6\x00\x00\x00rest": "bmp",
}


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
    for kind in ("jpg", "png", "gif", "webp", "bmp"):
        assert file_group(kind) == "img"
    assert file_group("pdf") == "pdf"
    assert file_group("txt") == "txt"
    assert file_group("zip") == "unknown"
    assert file_type_label("png") == "عکس PNG"
    assert file_type_label("pdf") == "PDF"
    assert file_type_label("xyz") == "نامشخص"

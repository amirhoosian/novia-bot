"""Stateful keyboards of the file tools — the ``/convert`` format picker.

The shared screens (main menu, tool menu, result row) live in
:mod:`apps.bridge.keyboards`; this module only holds the keyboards whose
buttons carry data owned by *this* app: a target format plus the handle of the
file to convert (``convert:<target>:<ref>``).

Both Telegram and Bale cap ``callback_data`` at 64 bytes, so the handle is the
short ``UploadedFile`` row id — never a raw platform file id.
"""

from __future__ import annotations

from apps.bridge.keyboards import FILES, HOME, nav_button
from apps.platforms.bale import build_inline_markup

#: ``callback_data`` prefix of the format picker.
CONVERT_PREFIX = "convert:"

#: Detected source group → target format → button label.
#:
#: What a file can become depends on what it *is* (see
#: :func:`apps.files.services.detect_file_type`), so the picker only offers
#: combinations that actually work instead of every format the bot knows.
CONVERT_TARGETS_BY_GROUP: dict[str, dict[str, str]] = {
    "pdf": {
        "txt": "📄 PDF → TXT",
        "docx": "📄 PDF → DOCX",
        "png": "🖼️ PDF → PNG",
        "jpg": "🖼️ PDF → JPG",
    },
    "docx": {"pdf": "📄 DOCX → PDF", "txt": "📄 DOCX → TXT", "pptx": "📄 DOCX → PPTX"},
    "txt": {
        "pdf": "📄 TXT → PDF",
        "docx": "📄 TXT → DOCX",
        "xlsx": "📊 TXT → XLSX",
        "pptx": "📄 TXT → PPTX",
    },
    "img": {
        "pdf": "📄 IMG → PDF",
        "txt": "📄 IMG → TXT (OCR)",
        "jpg": "🖼️ IMG → JPG",
        "webp": "🖼️ IMG → WEBP",
    },
    "xlsx": {"txt": "📊 XLSX → TXT", "csv": "📊 XLSX → CSV", "pdf": "📄 XLSX → PDF"},
    "pptx": {"txt": "📄 PPTX → TXT", "pdf": "📄 PPTX → PDF"},
    "audio": {
        "mp3": "🎵 MP3",
        "ogg": "🎵 OGG",
        "wav": "🎵 WAV",
    },
}


def convert_targets_for(group: str) -> dict[str, str]:
    """Target formats offered for a detected source group.

    Args:
        group: One of the keys of :data:`CONVERT_TARGETS_BY_GROUP`.

    Returns:
        ``target → button label`` (empty when the group is unknown).
    """
    return dict(CONVERT_TARGETS_BY_GROUP.get(group, {}))


def convert_data(target: str, ref: str) -> str | None:
    """Build ``convert:<target>:<ref>``, or ``None`` when it would be too long.

    Args:
        target: Destination format (``txt``, ``docx``, ``png`` …).
        ref: Handle of the file to convert (the ``UploadedFile`` row id).

    Returns:
        The ``callback_data``, or ``None`` when the button must be dropped.
    """
    if not target or not ref:
        return None
    data = f"{CONVERT_PREFIX}{target}:{ref}"
    return data if len(data.encode("utf-8")) <= 64 else None


def convert_targets_ikb(group: str, ref: str = "") -> dict:
    """Build the format picker shown the moment a file arrives for ``/convert``.

    Args:
        group: Detected source group (``pdf`` … ``img``).
        ref: Handle of the stored file, embedded in every target button.

    Returns:
        An ``InlineKeyboardMarkup`` with the valid targets plus
        ``[🔙 بازگشت]`` and ``[🏠 منو]``.
    """
    targets = [
        (label, data)
        for target, label in convert_targets_for(group).items()
        if (data := convert_data(target, ref))
    ]
    # One row per two targets keeps the picker compact on a phone; each row is
    # a flat list of (label, callback_data) pairs, which is the only shape
    # ``build_inline_markup`` serialises (a nested pair is silently dropped).
    rows: list[list[tuple[str, str]]] = [targets[i : i + 2] for i in range(0, len(targets), 2)]
    if rows:
        rows[-1].append(nav_button("🔙 بازگشت", FILES))
    else:
        rows.append([nav_button("🔙 بازگشت", FILES)])
    rows.append([nav_button("🏠 منو", HOME)])
    return build_inline_markup(rows)


def convert_prompt_text(kind_label: str) -> str:
    """Build the message that asks for a destination format.

    Args:
        kind_label: Human label of the detected source type.

    Returns:
        The Persian prompt text.
    """
    return f"🔄 نوع فایل تشخیص داده شد: <b>{kind_label}</b>\n\n" "فرمت مقصد را انتخاب کن:"


__all__ = [
    "CONVERT_PREFIX",
    "CONVERT_TARGETS_BY_GROUP",
    "convert_data",
    "convert_prompt_text",
    "convert_targets_for",
    "convert_targets_ikb",
]

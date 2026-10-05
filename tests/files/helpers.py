"""Shared helpers and fakes for the offline file-tool tests."""

import io

import pytest

from apps.bridge.commands import BaleCommandHandler

pytestmark = pytest.mark.django_db

SAMPLE = "سلام دنیا\nاین یک تست است\nسلام دنیا"


def make_pdf(text: str = "Hello PDF") -> bytes:
    """Build a tiny single-page PDF containing ``text`` (offline, via reportlab)."""
    from apps.files.services import text_to_pdf

    return text_to_pdf(text)


#: Every message the bot sends, whatever channel it uses (plain text,
#: glass keyboard, or an in-place progress edit).
OUTBOX: list[str] = []


class _StubConnector:
    """Connector that records everything instead of calling Bale."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.edits: list[str] = []
        #: Keyboard of each sent message (same order as ``messages``).
        self.markups: list[dict | None] = []
        #: Keyboard of each in-place edit (same order as ``edits``).
        self.edit_markups: list[dict | None] = []
        #: Ids of the messages the bot deleted (a retired progress line).
        self.deletes: list[str] = []
        #: Keyboard-only edits (a pressed button being stripped).
        self.markup_edits: list[dict] = []
        #: Every uploaded file with its real bytes (see :meth:`upload_file`).
        self.uploads: list[dict] = []

    def keyboard_after(self, needle: str) -> dict | None:
        """Inline keyboard attached to the message/edit carrying ``needle``.

        Args:
            needle: Substring of the message body.

        Returns:
            The markup, or ``None`` when that message has no glass keyboard.
        """
        for text, markup in zip(self.edits, self.edit_markups, strict=False):
            if needle in text and markup and markup.get("inline_keyboard"):
                return markup
        for text, markup in zip(self.messages, self.markups, strict=False):
            if needle in text and markup and markup.get("inline_keyboard"):
                return markup
        return None

    def reset(self) -> None:
        """Forget every recorded message, edit and keyboard."""
        self.messages.clear()
        self.edits.clear()
        self.markups.clear()
        self.edit_markups.clear()
        self.deletes.clear()
        self.markup_edits.clear()
        self.uploads.clear()

    def delete_message(self, chat_id, message_id):
        """Record the deletion (the message itself stays in the log)."""
        self.deletes.append(str(message_id))
        return {"ok": True}

    def edit_message_reply_markup(self, chat_id, message_id, markup):
        """Record a keyboard-only edit (buttons stripped after a press)."""
        self.markup_edits.append(markup)
        return {"message_id": message_id}

    def send_message(self, chat_id: str, text: str) -> dict:
        self.messages.append(text)
        self.markups.append(None)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def send_message_with_id(self, chat_id: str, text: str) -> str:
        self.messages.append(text)
        self.markups.append(None)
        OUTBOX.append(text)
        return str(len(self.messages))

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.messages.append(text)
        self.markups.append(markup)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def send_inline_keyboard(self, chat_id: str, text: str, buttons) -> dict:
        self.messages.append(text)
        self.markups.append(None)
        OUTBOX.append(text)
        return {"message_id": len(self.messages)}

    def edit_message_text(self, chat_id: str, message_id: int, text: str, markup=None):
        self.edits.append(text)
        self.edit_markups.append(markup)
        OUTBOX.append(text)
        return {"message_id": message_id}

    def upload_file(self, file, target_chat_ref: str, caption: str = "") -> dict:
        # Record the real bytes too, so an end-to-end test can assert on the
        # produced file (magic numbers, encodings) instead of only its name.
        self.uploads.append(
            {
                "filename": file.filename,
                "content": bytes(file.content or b""),
                "mime_type": file.mime_type,
                "caption": caption,
            }
        )
        OUTBOX.append(f"[file] {file.filename}")
        return {"message_id": len(self.messages)}

    def download_file(self, file_ref: str):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content=b"hi", filename="a.txt", mime_type="text/plain")


def dim_photo(size: tuple[int, int] = (420, 160)) -> bytes:
    """A low-resolution, low-contrast image (worst case in the wild)."""
    from io import BytesIO

    from PIL import Image, ImageDraw

    image = Image.new("L", size, 70)
    draw = ImageDraw.Draw(image)
    for index in range(3):
        draw.text((15, 20 + index * 40), "text", fill=120)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def progress_says(stub, needle: str) -> bool:
    """Return whether a text was delivered on any progress channel.

    The reporter edits the status message when possible and falls back to a
    normal message otherwise, so both are checked.

    Args:
        stub: The stub connector.
        needle: Substring to look for.

    Returns:
        ``True`` when the text was delivered.
    """
    return any(needle in text for text in stub.messages + stub.edits)


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Bale handler whose replies land in the shared :data:`OUTBOX`."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    handler.send_message = lambda chat_id, text: OUTBOX.append(text)  # type: ignore[method-assign]
    return handler, OUTBOX


def roundtrip_docx(data: bytes) -> str:
    """Read back a generated .docx and return its text."""
    import docx

    document = docx.Document(io.BytesIO(data))
    return "\n".join(p.text for p in document.paragraphs)

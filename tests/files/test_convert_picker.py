"""TASK 1 — ``/convert`` asks which format the file should become.

Before this change ``/convert`` silently produced TXT whatever the input was,
which is why the command looked broken. The picker now reads the *real* type
of the upload from its magic bytes and offers only the combinations that can
actually work — and the run starts from the copy already on disk instead of
downloading the file a second time.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.files.commands import (
    PendingActionStore,
    handle_document,
    handle_menu_label,
)

from .helpers import make_handler, roundtrip_docx

pytestmark = pytest.mark.django_db

PDF_TEXT = b"Hello from the PDF file"


@pytest.fixture
def flow():
    """Fresh handler with an empty pending-action store."""
    PendingActionStore.clear_all()
    handler, sent = make_handler()
    yield handler, sent
    PendingActionStore.clear_all()


def buttons_of(markup: dict) -> dict[str, str]:
    """Flatten an inline keyboard into ``label → callback_data``.

    Args:
        markup: The keyboard to read.

    Returns:
        The mapping.
    """
    return {
        str(button.get("text", "")): str(button.get("callback_data", ""))
        for row in markup.get("inline_keyboard", [])
        for button in row
    }


def picker_of(stub) -> dict:
    """The format picker attached to the status message.

    Args:
        stub: The stub connector.

    Returns:
        The keyboard.

    Raises:
        AssertionError: When no picker was shown (the old silent behaviour).
    """
    markup = stub.keyboard_after("فرمت مقصد")
    assert markup is not None, "/convert did not ask for a target format"
    return markup


def upload_for_convert(handler, stub, data: bytes, name: str, mime: str) -> dict:
    """Arm ``/convert`` and answer it with one download.

    Args:
        handler: Command handler.
        stub: Stub connector (used to read the picker).
        data: Bytes the download produces.
        name: Original file name.
        mime: Declared mime type.

    Returns:
        The format picker keyboard.
    """
    stub.reset()
    assert handle_menu_label(handler, "1", "2", "🔄 تبدیل") is True
    with patch("apps.files.commands._download", return_value=(data, name, mime)):
        handle_document(
            handler,
            "1",
            "2",
            {"file_id": "f1", "file_name": name, "file_size": len(data)},
        )
    return picker_of(stub)


def press(handler, stub, label: str, markup: dict) -> None:
    """Press a picker button exactly like the webhook would.

    Args:
        handler: Command handler (gives the platform name).
        stub: Stub connector.
        label: Button label to press.
        markup: The keyboard the label belongs to.
    """
    from apps.bridge.callbacks import dispatch_callback
    from apps.files import callbacks  # noqa: F401 - registers the convert: prefix

    data = buttons_of(markup)[label]
    assert data.startswith("convert:"), f"{label!r} is not a format button"
    assert len(data.encode("utf-8")) <= 64, "callback_data exceeds the 64-byte limit"
    # The press runs on this test's handler, not on a fresh one the platform
    # registry would otherwise build for the Bale platform.
    with patch("apps.bridge.commands.get_command_handler", return_value=handler):
        handled = dispatch_callback(
            platform=handler.platform_name,
            callback_data=data,
            callback_query_id="cb1",
            user_id="2",
            chat_id="1",
            message_id="1",
        )
    assert handled is True, "the convert: press was not dispatched"


def test_convert_asks_for_format(flow, stub_connector) -> None:
    """A PDF arriving for ``/convert`` gets a picker, not a surprise TXT."""
    handler, sent = flow
    from apps.files.services import text_to_pdf

    markup = upload_for_convert(
        handler, stub_connector, text_to_pdf("Hello"), "a.pdf", "application/pdf"
    )

    labels = list(buttons_of(markup))
    assert "📄 PDF → TXT" in labels
    assert "📄 PDF → DOCX" in labels
    assert "🖼️ PDF → PNG" in labels
    # Only combinations that work: no "PDF → PDF".
    assert not any("PDF → PDF" in label for label in labels)
    # Navigation on every picker, per the UX rules.
    assert "🔙 بازگشت" in labels
    assert labels[-1] == "🏠 منو"
    # Nothing was produced yet — the bot is waiting for a choice.
    assert not any("✅ انجام شد" in message for message in sent)
    assert not any(message.startswith("[file]") for message in sent)
    # The choice is remembered as the pending stage of this user.
    pending = PendingActionStore.get("bale", "2")
    assert pending is not None and pending[2] == PendingActionStore.STAGE_FORMAT


def test_convert_pdf_to_txt(flow, stub_connector) -> None:
    """PDF → TXT extracts the text and never downloads the file twice."""
    handler, sent = flow
    from apps.files.services import text_to_pdf

    markup = upload_for_convert(
        handler, stub_connector, text_to_pdf("Hello from the PDF file"), "a.pdf", "application/pdf"
    )

    uploads: list = []
    original_upload = stub_connector.upload_file

    def spy(file, target_chat_ref, caption=""):
        uploads.append(file)
        return original_upload(file, target_chat_ref, caption)

    stub_connector.upload_file = spy  # type: ignore[method-assign]
    # The parked copy is still on disk: pressing the target must not pay for
    # a second round trip to Telegram.
    with patch(
        "apps.files.commands._download",
        side_effect=AssertionError("the file was downloaded twice"),
    ):
        press(handler, stub_connector, "📄 PDF → TXT", markup)

    assert uploads, "no result was uploaded"
    assert uploads[0].filename == "converted.txt"
    assert PDF_TEXT.decode() in uploads[0].content.decode()
    assert any("✅ انجام شد" in message for message in sent)
    # The picker is spent: PANEL_LIFECYCLE deletes the whole message (the
    # flag-off path would only strip its buttons in place).
    assert "1" in stub_connector.deletes, "the picker outlived the choice"


def test_convert_pdf_to_docx(flow, stub_connector) -> None:
    """PDF → DOCX produces a real Word file that reads back."""
    handler, _sent = flow
    from apps.files.services import text_to_pdf

    markup = upload_for_convert(
        handler, stub_connector, text_to_pdf("Hello from the PDF file"), "a.pdf", "application/pdf"
    )
    uploads: list = []
    original_upload = stub_connector.upload_file

    def spy(file, target_chat_ref, caption=""):
        uploads.append(file)
        return original_upload(file, target_chat_ref, caption)

    stub_connector.upload_file = spy  # type: ignore[method-assign]

    press(handler, stub_connector, "📄 PDF → DOCX", markup)

    assert uploads[0].filename == "converted.docx"
    assert PDF_TEXT.decode() in roundtrip_docx(uploads[0].content)


def test_convert_docx_to_pdf(flow, stub_connector) -> None:
    """DOCX → PDF converts through the extracted text."""
    handler, _sent = flow
    import docx as docx_module

    document = docx_module.Document()
    document.add_paragraph("Hello from the Word file")
    import io

    buffer = io.BytesIO()
    document.save(buffer)

    markup = upload_for_convert(
        handler,
        stub_connector,
        buffer.getvalue(),
        "a.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    labels = list(buttons_of(markup))
    assert "📄 DOCX → PDF" in labels and "📄 DOCX → TXT" in labels
    assert "📄 DOCX → PNG" not in labels, "a Word file cannot become a PNG"

    uploads: list = []
    original_upload = stub_connector.upload_file

    def spy(file, target_chat_ref, caption=""):
        uploads.append(file)
        return original_upload(file, target_chat_ref, caption)

    stub_connector.upload_file = spy  # type: ignore[method-assign]

    press(handler, stub_connector, "📄 DOCX → PDF", markup)

    assert uploads[0].filename == "converted.pdf"
    assert uploads[0].content.startswith(b"%PDF")


def test_convert_img_to_pdf(flow, stub_connector) -> None:
    """An image gets image targets — and becomes a real one-page PDF."""
    handler, _sent = flow
    from .helpers import dim_photo

    markup = upload_for_convert(handler, stub_connector, dim_photo(), "pic.png", "image/png")
    labels = list(buttons_of(markup))
    assert "📄 IMG → PDF" in labels
    assert "📄 IMG → TXT (OCR)" in labels
    assert "📄 IMG → PNG" not in labels, "an image is already a PNG"

    uploads: list = []
    original_upload = stub_connector.upload_file

    def spy(file, target_chat_ref, caption=""):
        uploads.append(file)
        return original_upload(file, target_chat_ref, caption)

    stub_connector.upload_file = spy  # type: ignore[method-assign]

    press(handler, stub_connector, "📄 IMG → PDF", markup)

    assert uploads[0].filename == "pic.pdf"
    assert uploads[0].content.startswith(b"%PDF")


def test_convert_txt_picker_offers_pdf_and_docx(flow, stub_connector) -> None:
    """Plain text is offered the two conversions that make sense for it."""
    handler, _sent = flow
    markup = upload_for_convert(
        handler, stub_connector, "سلام دنیا\n".encode(), "notes.txt", "text/plain"
    )
    labels = list(buttons_of(markup))
    assert labels[:2] == ["📄 TXT → PDF", "📄 TXT → DOCX"]

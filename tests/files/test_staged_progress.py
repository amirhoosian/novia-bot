"""The staged progress UI and the menu-label → tool flow.

The file menu is a keyboard of Persian labels; every tool must be reachable
from that label, and every run must walk the same stages of **one** status
message: ⬇️ live download % → ⚙️ animated processing → ⬆️ upload estimate →
✅ a headline with the elapsed time (and no bar at all).
"""

from unittest.mock import patch

import pytest

from apps.files.commands import (
    MENU_LABELS,
    PendingActionStore,
    handle_document,
    handle_menu_label,
    resolve_action,
)
from apps.files.progress import progress_bar

from .helpers import make_handler

pytestmark = pytest.mark.django_db


@pytest.fixture
def flow():
    """Fresh handler with an empty pending-action store."""
    PendingActionStore.clear_all()
    handler, sent = make_handler()
    yield handler, sent
    PendingActionStore.clear_all()


def stages_of(stub) -> list[str]:
    """The status message followed by every in-place edit of it."""
    status = [m for m in stub.messages if m.startswith("⏳")]
    assert len(status) == 1, "the progress must be ONE message, edited in place"
    return [status[0], *stub.edits]


def test_progress_bar_stages(flow, stub_connector) -> None:
    """⬇️ 0→100 % → ⚙️ animated → ⬆️ estimate → ✅ headline without a bar."""
    handler, sent = flow
    assert progress_bar(0) == "░░░░░░░░░░ ۰٪"
    assert progress_bar(20) == "▓▓░░░░░░░░ ۲۰٪"
    assert progress_bar(50) == "▓▓▓▓▓░░░░░ ۵۰٪"
    assert progress_bar(60) == "▓▓▓▓▓▓░░░░ ۶۰٪"
    assert progress_bar(80) == "▓▓▓▓▓▓▓▓░░ ۸۰٪"
    assert progress_bar(100) == "▓▓▓▓▓▓▓▓▓▓ ۱۰۰٪"

    handler.handle_command("1", "2", "/convert pdf")
    with patch(
        "apps.files.commands._download",
        return_value=(b"hello world", "a.txt", "text/plain"),
    ):
        handle_document(
            handler,
            "1",
            "2",
            {"file_id": "f1", "file_name": "a.txt", "file_size": 11},
        )

    stages = stages_of(stub_connector)
    assert "📥 فایل دریافت شد: a.txt" in stages[0]
    assert "در حال دانلود از تلگرام" in stages[0]
    # The download starts empty and is closed at 100 % before the tool runs.
    assert progress_bar(0) in stages[0]
    assert any(progress_bar(100) in s for s in stages[1:3])
    # ⚙️ the Persian name of the running tool, on an animated bar.
    assert any("تبدیل" in s and "در حال اجرا" in s for s in stages)
    # ⬆️ the upload estimate is a percentage again.
    assert any(progress_bar(60) in s and "آپلود" in s for s in stages)
    # ✅ completion is a headline with the elapsed time — and never a bar.
    done = next(m for m in sent if "✅ انجام شد در" in m)
    assert progress_bar(100) not in done, "the final line must not show a bar"
    assert "فایل نتیجه ارسال شد" in done
    # "done" must never precede the delivery it announces.
    upload_index = next(i for i, m in enumerate(sent) if m.startswith("[file]"))
    done_index = next(i for i, m in enumerate(sent) if "✅ انجام شد در" in m)
    assert upload_index < done_index, "the status said done before the file was sent"


def test_extract_flow(flow, stub_connector) -> None:
    """Button → file → staged progress → extracted text delivered."""
    handler, sent = flow
    assert handle_menu_label(handler, "1", "2", "📄 استخراج متن") is True
    assert any("فایل PDF/DOCX/TXT" in m for m in sent)

    with patch(
        "apps.files.commands._download",
        return_value=("سلام دنیا".encode(), "notes.txt", "text/plain"),
    ):
        assert (
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": "f1", "file_name": "notes.txt", "file_size": 9},
            )
            is True
        )

    # The extraction ships as a downloadable .txt (Persian RTL text is
    # unreadable in a truncated chat message) plus a readable closing report.
    uploads = [m for m in sent if m.startswith("[file]")]
    assert uploads and uploads[0].endswith(".txt"), "the .txt was never delivered"
    assert any("متن استخراج شد" in m for m in stub_connector.messages)
    stages = stages_of(stub_connector)
    assert any("استخراج متن" in stage for stage in stages)


def test_extract_long_text_is_uploaded_as_a_file(flow, stub_connector) -> None:
    """A document too long for one message is delivered as a .txt file."""
    handler, sent = flow
    long_text = "\n".join(f"خط شماره {i} برای تست" for i in range(900))
    handler.handle_command("1", "2", "/extract")
    with patch(
        "apps.files.commands._download",
        return_value=(long_text.encode(), "big.txt", "text/plain"),
    ):
        handle_document(handler, "1", "2", {"file_id": "f1", "file_name": "big.txt"})

    uploads = [m for m in sent if m.startswith("[file]")]
    assert uploads, "the full text was never delivered"
    assert uploads[0].endswith(".txt")
    # Every extraction is a .txt now, so the closing line carries the report
    # rather than a separate "sent as file" sentence.
    assert any("متن استخراج شد" in m for m in stub_connector.messages)


def test_convert_flow(flow, stub_connector) -> None:
    """convert → the converted file is uploaded after the upload stage."""
    handler, sent = flow
    handler.handle_command("1", "2", "/convert pdf")
    with patch(
        "apps.files.commands._download",
        return_value=(b"hello", "a.txt", "text/plain"),
    ):
        handle_document(handler, "1", "2", {"file_id": "f1", "file_name": "a.txt"})

    assert any(m.startswith("[file]") for m in sent), "converted file was not uploaded"
    stages = stages_of(stub_connector)
    assert any("آپلود" in stage for stage in stages)
    assert any("✅ انجام شد" in m for m in sent)


def test_ocr_flow(flow, stub_connector) -> None:
    """ocr runs end-to-end when this machine can OCR at all."""
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    from apps.files.services import available_ocr_languages

    if not available_ocr_languages():
        pytest.skip("Tesseract (with language data) is not installed")

    image = Image.new("RGB", (700, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 40), "HELLO WORLD", fill="black", font=ImageFont.load_default(size=72))
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    handler, sent = flow
    handler.handle_command("1", "2", "/ocr")
    with patch(
        "apps.files.commands._download",
        return_value=(buffer.getvalue(), "photo.png", "image/png"),
    ):
        assert (
            handle_document(handler, "1", "2", {"file_id": "f1", "file_name": "photo.png"}) is True
        )

    stages = stages_of(stub_connector)
    assert any("تایپ نوری" in stage for stage in stages), "no stage named the OCR tool"
    assert not any("❌" in stage for stage in stages), "OCR failed on a plain screenshot"
    assert any("متن تصویر استخراج شد" in m for m in sent)


def test_reply_keyboard_triggers_pending_action(flow) -> None:
    """Tapping a menu label arms the tool — labels are not commands."""
    handler, sent = flow
    assert handle_menu_label(handler, "1", "2", "🔢 شمارش کلمات") is True
    assert any("بفرستید" in m for m in sent)
    # ``make_handler`` builds a Bale handler, so the key is ("bale", "2").
    pending = PendingActionStore.get("bale", "2")
    assert pending is not None and pending[0] == "wordcount"


@pytest.mark.parametrize(
    ("label", "action"),
    [
        ("📄 استخراج متن", "extract"),
        ("🔄 تبدیل", "convert"),
        ("🔍 تایپ نوری (OCR)", "ocr"),
        ("🧩 ادغام", "merge"),
        ("✂️ تقسیم", "split"),
        ("🗜 فشرده‌سازی", "compress"),
        ("🔢 شمارش کلمات", "wordcount"),
        ("🔠 بزرگ", "upper"),
        ("🔡 کوچک", "lower"),
        ("✂️ حذف فاصله", "trim"),
        ("🧹 حذف تکراری", "dedupe"),
        ("🔢 شمارش عبارت", "count"),
    ],
)
def test_every_button_label_resolves_to_its_tool(label: str, action: str) -> None:
    assert resolve_action(label) == (action, "")


def test_every_menu_label_matches_the_keyboard() -> None:
    """MENU_LABELS and ``files_ikb()`` may never drift apart."""
    from apps.bridge.keyboards import files_ikb

    buttons = [
        (button.get("text", ""), str(button.get("callback_data", "")).removeprefix("act:f:"))
        for row in files_ikb().get("inline_keyboard", [])
        for button in row
    ]
    tool_buttons = [(text, action) for text, action in buttons if action in MENU_LABELS.values()]
    assert tool_buttons, "the file menu had no tool buttons"
    for text, action in tool_buttons:
        assert MENU_LABELS.get(text) == action, f"button {text!r} no longer maps to {action}"
    assert len(MENU_LABELS) == len(tool_buttons), "a tool button is missing from MENU_LABELS"


def test_count_from_the_menu_asks_for_the_needle_first(flow) -> None:
    """The count button cannot know the phrase: it asks for it, then the text."""
    from apps.files.commands import handle_plain_text

    handler, sent = flow
    assert handle_menu_label(handler, "1", "2", "🔢 شمارش عبارت") is True
    assert any("چه عبارتی" in m for m in sent)
    pending = PendingActionStore.get("bale", "2")
    assert pending is not None and pending[2] == PendingActionStore.STAGE_NEEDLE

    sent.clear()
    assert handle_plain_text(handler, "1", "2", "سلام") is True
    assert any("سلام" in m and "شمرده شود" in m for m in sent)
    pending = PendingActionStore.get("bale", "2")
    assert pending is not None
    assert (pending.action, pending.argument, pending.stage) == (
        "count",
        "سلام",
        PendingActionStore.STAGE_READY,
    )

    sent.clear()
    assert handle_plain_text(handler, "1", "2", "سلام دنیا سلام") is True
    assert any("«سلام»: 2 بار" in m for m in sent)


def test_file_pending_answers_instead_of_staying_silent(flow) -> None:
    """Text sent while a file is expected still gets an answer."""
    from apps.files.commands import handle_plain_text

    handler, sent = flow
    handler.handle_command("1", "2", "/extract")
    sent.clear()
    assert handle_plain_text(handler, "1", "2", "سلام") is True
    assert any("در انتظار فایل" in m for m in sent)


def test_the_file_hint_is_not_repeated_on_every_message(flow) -> None:
    """One hint per attempt: chatting in between must not loop it forever."""
    from apps.files.commands import handle_plain_text

    handler, sent = flow
    handler.handle_command("1", "2", "/extract")
    sent.clear()

    assert handle_plain_text(handler, "1", "2", "سلام") is True
    assert sum("در انتظار فایل" in m for m in sent) == 1
    assert handle_plain_text(handler, "1", "2", "خوبی؟") is True
    assert sum("در انتظار فایل" in m for m in sent) == 1, "the same hint was repeated"

    # Starting over makes the hint legitimate again.
    handler.handle_command("1", "2", "/compress")
    assert handle_plain_text(handler, "1", "2", "یکی دیگر") is True
    assert sum("در انتظار فایل" in m for m in sent) == 2


def test_the_caption_outranks_an_older_choice(flow) -> None:
    """A file labelled «📄 استخراج متن» runs extract even if another tool is armed."""
    handler, sent = flow
    handler.handle_command("1", "2", "/upper")  # armed by an earlier message
    sent.clear()

    with patch(
        "apps.files.commands._download",
        return_value=("سلام دنیا".encode(), "notes.txt", "text/plain"),
    ):
        assert (
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": "f1", "file_name": "notes.txt"},
                caption="📄 استخراج متن",
            )
            is True
        )

    assert any("متن استخراج شد" in m for m in sent)
    assert not any("عملیات" in m for m in sent), "the stale /upper choice won"
    assert PendingActionStore.get("bale", "2") is None, "the caption tool was left armed"


def test_merge_flow_walks_every_stage(flow, stub_connector) -> None:
    """Collecting parts and finalising /merge is staged like every other tool."""
    from .helpers import make_pdf

    handler, sent = flow
    assert handle_menu_label(handler, "1", "2", "🧩 ادغام") is True
    pdf = make_pdf("page one")
    for ref, name in (("f1", "a.pdf"), ("f2", "b.pdf")):
        with patch(
            "apps.files.commands._download",
            return_value=(pdf, name, "application/pdf"),
        ):
            assert handle_document(handler, "1", "2", {"file_id": ref, "file_name": name}) is True

    sent.clear()
    stub_connector.messages.clear()
    stub_connector.edits.clear()
    handler.handle_command("1", "2", "/merge")

    stages = stages_of(stub_connector)
    assert progress_bar(0) in stages[0]
    assert any("ادغام" in s and "در حال اجرا" in s for s in stages)
    assert any(progress_bar(60) in s for s in stages)
    done = next(m for m in sent if "✅ انجام شد در" in m)
    assert progress_bar(100) not in done, "the final line must not show a bar"
    assert any(m.startswith("[file]") for m in sent), "merged PDF was not delivered"

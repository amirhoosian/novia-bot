"""Inline ("glass") keyboard tests for the user-facing commands.

The admin panel keeps its reply keyboard — these tests only assert that the
*user-facing* commands attach inline keyboards and that pressing a button
either edits the message in place (navigation) or runs a command (actions).
"""

from unittest.mock import patch

import pytest

from tests.test_webhook_integration import SENT, Outbox, post, text_update

pytestmark = pytest.mark.django_db
#: User-facing commands that must answer with an inline keyboard.
NAV_COMMANDS = [
    "/start",
    "/help",
    "/about",
    "/status",
    "/files",
    "/wallet",
    "/history",
    "/plans",
    "/my_subscription",
    "/cancel_subscription",
    "/reset",
    "/nonsense",
]


def callback_update(data: str, message_id: int | None = 42, chat_id: int = 77) -> dict:
    """Build a Bale ``callback_query`` update (optionally without a message)."""
    callback: dict = {"id": "cb1", "from": {"id": 1000}, "data": data}
    if message_id is not None:
        callback["message"] = {"message_id": message_id, "chat": {"id": chat_id}}
    return {"callback_query": callback}


def labels(markup: dict) -> list[str]:
    """Flatten an ``InlineKeyboardMarkup`` into a list of button labels."""
    return [
        str(button.get("text", "")) for row in markup.get("inline_keyboard", []) for button in row
    ]


@pytest.fixture
def outbox() -> Outbox:
    """Fresh outbound collector for each test (shares the webhook outbox)."""
    SENT.messages.clear()
    SENT.invoices.clear()
    SENT.uploads.clear()
    SENT.markups.clear()
    SENT.edits.clear()
    return SENT


@pytest.fixture(autouse=True)
def patch_connector():
    """Never touch the real Bale API in these tests."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    with patch("apps.platforms.telegram.TelegramConnector", return_value=SENT):
        with patch("apps.platforms.registry.get_connector", return_value=SENT):
            yield
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.mark.parametrize("command", NAV_COMMANDS)
def test_user_command_answers_with_inline_keyboard(command: str, outbox) -> None:
    """Every user-facing command sends at least one inline button."""
    response = post(text_update(command))
    assert response.status_code == 200
    assert outbox.markups, f"{command} produced no inline keyboard"
    assert labels(outbox.markups[-1]), f"{command} sent an empty keyboard"


def test_start_menu_has_all_sections(outbox) -> None:
    """The /start menu offers AI, files, wallet, subscription, help, about."""
    post(text_update("/start"))
    texts = labels(outbox.markups[-1])
    joined = " ".join(texts)
    for needle in ("هوش مصنوعی", "ابزار فایل", "کیف پول", "اشتراک", "راهنما", "درباره"):
        assert needle in joined, f"missing section {needle!r} in {texts}"


def test_plans_keyboard_offers_one_buy_button_per_plan(outbox) -> None:
    """/plans renders a clickable buy button for every active plan.

    The MENU_V2 dashboard prices each tier inline, so the buttons carry the
    ``user:plan:`` callback (the legacy ``act:buy:`` row is the flag-off path).
    """
    from apps.subscriptions.models import Plan

    Plan.objects.create(code="pro", title="حرفه‌ای", price=50_000, duration_days=30)
    Plan.objects.create(code="free", title="رایگان", price=0, duration_days=30, is_default=True)

    post(text_update("/plans"))
    buttons = [b for row in outbox.markups[-1]["inline_keyboard"] for b in row]
    buys = [b for b in buttons if b.get("callback_data", "").startswith(("user:plan:", "act:buy:"))]
    assert {b["callback_data"] for b in buys} == {"user:plan:pro", "user:plan:free"}


def test_nav_press_edits_message_in_place(outbox) -> None:
    """Pressing a nav button rewrites the same message instead of spamming."""
    response = post(callback_update("nav:files", message_id=42))
    assert response.json()["event"] == "callback"
    assert outbox.edits, "navigation did not edit the message in place"
    edit = outbox.edits[-1]
    assert edit["message_id"] == 42
    assert "ابزارهای آفلاین" in edit["text"]
    assert labels(edit["markup"]), "navigated screen has no keyboard"


def test_nav_press_without_message_id_sends_new_message(outbox) -> None:
    """Old clients that drop the message id still get a usable screen."""
    response = post(callback_update("nav:home", message_id=None))
    assert response.json()["event"] == "callback"
    assert not outbox.edits
    assert outbox.markups, "no screen was sent for a message-less callback"


def test_action_button_runs_the_matching_command(outbox) -> None:
    """``act:f:upper`` arms the offline /upper tool (no AI key needed)."""
    from apps.files.commands import PendingActionStore

    post(callback_update("act:f:upper"))
    assert PendingActionStore.get("telegram", "1000") is not None
    assert any("متن خود را بفرستید" in text for _, text in outbox.messages)
    PendingActionStore.clear("telegram", "1")


def test_reset_action_button_clears_history(outbox) -> None:
    """The "♻️ پاک کردن چت" button on an AI answer really clears the chat."""
    post(callback_update("act:ai:reset"))
    assert any("پاک شد" in text for _, text in outbox.messages)


def test_buy_action_opens_subscribe(outbox) -> None:
    """``act:buy:<code>`` maps to ``/subscribe <code>``."""
    response = post(callback_update("act:buy:pro"))
    assert response.json()["event"] == "callback"
    assert outbox.messages, "buying a plan produced no reply"


def test_keyboard_failure_falls_back_to_plain_text(outbox, monkeypatch) -> None:
    """A broken markup path must never swallow the reply."""

    def boom(*args, **kwargs):
        raise RuntimeError("markup unavailable")

    monkeypatch.setattr(SENT, "send_message_with_markup", boom, raising=True)
    response = post(text_update("/start"))
    assert response.status_code == 200
    assert not outbox.markups
    assert any("خوش‌آمدید" in text for _, text in outbox.messages)


def test_admin_reply_keyboard_is_untouched(outbox) -> None:
    """/admin still answers with the plain reply-keyboard menu text."""
    from apps.adminpanel.models import AdminRole, AdminUser

    AdminUser.objects.create(user_id="1008962574", platform="telegram", role=AdminRole.MAIN)
    post(text_update("/admin", user_id="1008962574", chat_id=1008962574))
    assert any("پنل مدیریت" in text for _, text in outbox.messages)
    assert not outbox.markups, "the admin menu must not use an inline keyboard"

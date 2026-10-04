"""USER_DASHBOARDS — the ``user:`` dashboards behind the MENU_V2 reply keys.

Boundaries under test:

* **wallet** — 💳 renders balance + latest transactions + quick top-up rows;
* **plans** — 📦 renders subscription status, wallet balance and one
  ``user:plan:`` button per tier;
* **checkout** — picking a tier auto-checks the balance and offers exactly
  the options that make sense (wallet pay / card / recharge);
* **purchase** — ``user:buy:`` withdraws and activates atomically, and a
  short balance answers an alert instead of half-selling;
* **top-up / support** — the quick amount arms the receipt step, the support
  key retires its parent menu and opens the clean ticket prompt;
* **flag** — ``FEATURE_USER_DASHBOARDS=false`` answers every dashboard press
  honestly and renders nothing.
"""

from __future__ import annotations

import json

import pytest
from django.test import Client

from apps.bridge.dashboard import INACTIVE
from apps.subscriptions.models import Plan, Subscription
from config.feature_flags import FEATURE_FLAGS

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"
USER = 4242
CHAT = 77


class Outbox:
    """A recording stand-in for the telegram connector (no network, ever)."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.markups: list[tuple[str, str, dict]] = []
        self.edits: list[tuple[str, int, str, dict | None]] = []
        self.inline: list[tuple[str, str, list]] = []
        self.answers: list[tuple[str, str, bool]] = []
        self.deletes: list[str] = []
        self.keyboards: list[list] = []
        self._next_id = 100

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def send_message(self, chat_id: str, text: str) -> dict:
        self.messages.append((str(chat_id), str(text)))
        return {"message_id": self._new_id()}

    def send_message_with_keyboard(
        self, chat_id: str, text: str, keyboard: list, placeholder: str = ""
    ) -> dict:
        self.messages.append((str(chat_id), str(text)))
        self.keyboards.append(keyboard)
        return {"message_id": self._new_id()}

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.markups.append((str(chat_id), str(text), markup))
        return {"message_id": self._new_id()}

    def send_inline_keyboard(self, chat_id: str, text: str, buttons: list) -> dict:
        self.inline.append((str(chat_id), str(text), buttons))
        return {"message_id": self._new_id()}

    def send_message_with_id(self, chat_id: str, text: str) -> int:
        self.messages.append((str(chat_id), str(text)))
        return self._new_id()

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        self.edits.append((str(chat_id), int(message_id), str(text), markup))
        return {"message_id": message_id}

    def edit_message_reply_markup(self, chat_id: str, message_id: int, markup: dict) -> dict:
        self.edits.append((str(chat_id), int(message_id), "", markup))
        return {"message_id": message_id}

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> dict:
        self.answers.append((str(callback_query_id), str(text), bool(show_alert)))
        return {"ok": True}

    def delete_message(self, chat_id: str, message_id: int) -> dict:
        self.deletes.append(str(message_id))
        return {"ok": True}


@pytest.fixture(autouse=True)
def clean_pending():
    """In-process stores are shared — never leak a pending state."""
    from apps.payments.topup import PendingTopUp
    from apps.support.commands import _PENDING

    PendingTopUp.clear_all()
    _PENDING.clear()
    yield
    PendingTopUp.clear_all()
    _PENDING.clear()


@pytest.fixture
def env(monkeypatch):
    """Pin the platform, the main admin and the bot token."""
    from apps.bridge import commands as bridge_commands

    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    bridge_commands._COMMAND_HANDLERS.clear()
    yield monkeypatch
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.fixture
def outbox():
    """Never touch the real platform APIs; record the payloads instead."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    box = Outbox()
    from unittest.mock import patch

    with patch("apps.platforms.telegram.TelegramConnector", return_value=box):
        with patch("apps.platforms.registry.get_connector", return_value=box):
            yield box
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.fixture
def plans():
    """A paid and a free tier."""
    return (
        Plan.objects.create(code="pro", title="حرفه‌ای", price=50_000, duration_days=30),
        Plan.objects.create(code="free", title="رایگان", price=0, duration_days=30),
    )


@pytest.fixture
def card():
    """An active card (a card top-up refuses to exist without one)."""
    from apps.payments.models import CardInfo

    return CardInfo.objects.create(
        card_number="6037000000000000",
        card_holder="نویدیا",
        bank_name="ملی",
        is_active=True,
    )


def post(update: dict):
    """POST one raw Telegram update to the webhook."""
    return Client().post(WEBHOOK, data=json.dumps(update), content_type="application/json")


def text_message(text: str, *, user_id: int = USER) -> dict:
    """Build a private-text update."""
    return {
        "update_id": 7,
        "message": {
            "message_id": 3,
            "from": {"id": user_id, "first_name": "Amir"},
            "chat": {"id": user_id, "type": "private"},
            "date": 1700000000,
            "text": text,
        },
    }


def callback_update(data: str, *, message_id: int | None = 42) -> dict:
    """Build a ``callback_query`` update for one ``user:`` press."""
    callback: dict = {"id": "cb1", "from": {"id": USER}, "data": data}
    if message_id is not None:
        callback["message"] = {"message_id": message_id, "chat": {"id": CHAT}}
    return {"update_id": 9, "callback_query": callback}


def press(data: str, *, message_id: int | None = 42) -> dict:
    """Press one ``user:`` button."""
    return post(callback_update(data, message_id=message_id))


def markup_pairs(markup: dict | None) -> list[tuple[str, str]]:
    """Flatten an ``InlineKeyboardMarkup`` into ``(label, callback_data)`` pairs."""
    pairs: list[tuple[str, str]] = []
    for row in (markup or {}).get("inline_keyboard") or []:
        for button in row:
            pairs.append((str(button.get("text", "")), str(button.get("callback_data", ""))))
    return pairs


def last_edit(outbox) -> tuple[str, dict | None]:
    """Return the ``(text, markup)`` of the most recent in-place edit."""
    _chat_id, _message_id, text, markup = outbox.edits[-1]
    return text, markup


def deposit(amount: int) -> None:
    """Fund the test user's wallet on the active platform."""
    from apps.wallet.services import WalletService

    WalletService.deposit(user_id=str(USER), amount=amount)


def balance() -> int:
    from apps.wallet.services import WalletService

    return WalletService.balance_of(user_id=str(USER), platform="telegram")


# --- wallet dashboard --------------------------------------------------------


def test_wallet_dashboard_shows_balance_history_and_topups(env, outbox) -> None:
    deposit(75_000)
    from apps.wallet.services import WalletService

    WalletService.deposit(user_id=str(USER), amount=1_000, description="شارژ تست")

    response = press("user:wallet")
    assert response.status_code == 200

    text, markup = last_edit(outbox)
    assert "76,000" in text
    assert "موجودی" in text
    assert "شارژ تست" in text, "the history block is missing"
    assert "آخرین تراکنش‌ها" in text
    pairs = markup_pairs(markup)
    assert ("❌ بستن", "user:close") in pairs
    assert any(data.startswith("user:topup:") for _label, data in pairs)
    assert any(data == "nav:history" for _label, data in pairs)


def test_wallet_dashboard_of_a_poor_user_offers_topup(env, outbox) -> None:
    press("user:wallet")

    text, markup = last_edit(outbox)
    assert "هنوز تراکنشی ثبت نشده" in text
    tops = [data for _label, data in markup_pairs(markup) if data.startswith("user:topup:")]
    assert tops == ["user:topup:100000", "user:topup:200000", "user:topup:500000"]


# --- plans dashboard ---------------------------------------------------------


def test_plans_dashboard_shows_status_balance_and_one_button_per_plan(env, outbox, plans) -> None:
    deposit(1_000_000)

    response = press("user:plans")
    assert response.status_code == 200

    text, markup = last_edit(outbox)
    assert "وضعیت اشتراک" in text
    assert "1,000,000" in text
    assert "حرفه‌ای" in text and "رایگان" in text
    pairs = markup_pairs(markup)
    codes = {data for _label, data in pairs if data.startswith("user:plan:")}
    assert codes == {"user:plan:pro", "user:plan:free"}
    assert ("❌ بستن", "user:close") in pairs
    assert ("⭐ اشتراک من", "nav:mysub") in pairs


def test_plans_dashboard_without_plans_is_honest(env, outbox) -> None:
    press("user:plans")

    text, _markup = last_edit(outbox)
    assert "🚧" in text


# --- checkout ----------------------------------------------------------------


def test_checkout_with_enough_balance_offers_wallet_and_card(env, outbox, plans) -> None:
    deposit(200_000)

    press("user:plan:pro")
    text, markup = last_edit(outbox)
    assert "50,000" in text
    assert "200,000" in text
    pairs = markup_pairs(markup)
    assert ("💳 پرداخت از کیف پول (50,000 ریال)", "user:buy:pro") in pairs
    assert ("🧾 کارت به کارت", "user:card:pro") in pairs
    assert ("📦 همه پلن‌ها", "user:plans") in pairs


def test_checkout_with_a_short_balance_offers_recharge_first(env, outbox, plans) -> None:
    deposit(10_000)

    press("user:plan:pro")
    _text, markup = last_edit(outbox)
    pairs = markup_pairs(markup)
    assert ("⬆️ شارژ کیف پول و خرید", "user:topup") in pairs
    assert ("🧾 خرید با کارت به کارت", "user:card:pro") in pairs
    assert not any(data.startswith("user:buy:") for _label, data in pairs)


def test_checkout_of_a_free_tier_activates_directly(env, outbox, plans) -> None:
    press("user:plan:free")

    _text, markup = last_edit(outbox)
    assert ("✅ فعال‌سازی رایگان", "user:buy:free") in markup_pairs(markup)


def test_an_unknown_plan_answers_an_alert_and_renders_nothing(env, outbox) -> None:
    press("user:plan:ghost")

    assert not outbox.edits
    assert outbox.answers[-1][1] == "چنین پلنی پیدا نشد."
    assert outbox.answers[-1][2] is True


# --- wallet purchase ---------------------------------------------------------


def test_wallet_purchase_withdraws_and_activates(env, outbox, plans) -> None:
    deposit(200_000)

    press("user:buy:pro")

    assert Subscription.objects.filter(platform="telegram", user_id=str(USER)).exists()
    assert balance() == 150_000
    assert outbox.answers[-1] == ("cb1", "✅ خرید انجام شد.", False)
    text, _markup = last_edit(outbox)
    assert "✅ اشتراک فعال شد" in text


def test_wallet_purchase_needs_the_balance(env, outbox, plans) -> None:
    press("user:buy:pro")

    assert not Subscription.objects.filter(platform="telegram", user_id=str(USER)).exists()
    assert outbox.answers[-1] == ("cb1", "موجودی کیف پول کافی نیست.", True)
    # The checkout screen comes back with the recharge option.
    _text, markup = last_edit(outbox)
    assert ("⬆️ شارژ کیف پول و خرید", "user:topup") in markup_pairs(markup)


def test_free_tier_purchase_activates_without_a_wallet(env, outbox, plans) -> None:
    press("user:buy:free")

    assert Subscription.objects.filter(platform="telegram", user_id=str(USER)).exists()
    assert balance() == 0
    assert outbox.answers[-1] == ("cb1", "✅ اشتراک فعال شد.", False)


# --- quick top-up -------------------------------------------------------------


def test_quick_topup_arms_the_receipt_step(env, outbox, plans, card) -> None:
    from apps.payments.topup import PendingTopUp

    press("user:topup:100000")

    topup_id = PendingTopUp.get("telegram", str(USER))
    assert topup_id is not None

    text, markup = last_edit(outbox)
    assert "در انتظار رسید" in text
    assert "100,000" in text
    assert ("⬆️ مبلغ دیگر", "user:topup") in markup_pairs(markup)


def test_topup_options_show_the_card(env, outbox, card) -> None:
    press("user:topup")

    text, markup = last_edit(outbox)
    assert "6037000000000000" in text
    tops = [data for _label, data in markup_pairs(markup) if data.startswith("user:topup:")]
    assert tops == ["user:topup:100000", "user:topup:200000", "user:topup:500000"]


# --- support ------------------------------------------------------------------


def test_support_key_retires_the_parent_and_opens_the_prompt(env, outbox) -> None:
    from apps.support.commands import ASK_MESSAGE, get_pending

    press("user:support")

    assert "42" in outbox.deletes, "the parent menu outlived the workflow start"
    assert any(text == ASK_MESSAGE for _chat, text in outbox.messages)
    assert get_pending("telegram", str(USER)) is not None


# --- flag ---------------------------------------------------------------------


def test_dashboards_flag_off_answers_honestly_and_renders_nothing(env, outbox, monkeypatch) -> None:
    monkeypatch.setitem(FEATURE_FLAGS, "USER_DASHBOARDS", False)

    response = press("user:wallet")

    assert response.status_code == 200
    assert not outbox.edits
    assert not outbox.markups
    assert outbox.answers[-1] == ("cb1", INACTIVE, True)

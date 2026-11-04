"""The native inline super-admin panel behind ``/admin`` (``adm:`` buttons).

Boundaries under test:

* **render** — ``/admin`` answers the owner with the Persian header and the
  six glass buttons, while a flag-off run or a sub-admin keeps the legacy
  reply-keyboard menu byte-for-byte;
* **RBAC** — a non-owner press is answered with the exact ``rbac.DENIED``
  alert and renders nothing: no edit, no send, no audit row;
* **sections** — revenue statistics, the gateway switch, the AI key pool,
  the CRM (charge / gift), the error health screen and the log channel, each
  behind its own feature flag and each mutation written to the audit log;
* **navigation** — a press edits the pressed message in place and falls back
  to a fresh inline message when the client dropped the message id;
* **prompts** — the in-memory ``platform:user`` store that catches the value
  typed right after ``ai:add`` / ``crm:find`` / ``logs:set`` (owner-only,
  never swallowed by a second message).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.test import Client

from apps.adminpanel import panel
from apps.adminpanel.models import AdminAuditLog
from apps.adminpanel.rbac import DENIED
from apps.adminpanel.services import AdminService
from apps.core import system_config
from apps.core.errors import STABLE_TEXT
from apps.core.models import SystemErrorLog
from apps.logs import channel
from apps.payments.models import CardInfo
from apps.payments.topup import TopUpService
from apps.subscriptions.models import Plan, Subscription
from apps.users.services import upsert_from_update
from apps.wallet.services import WalletService
from config.feature_flags import FEATURE_FLAGS
from tests.payment_fixtures import receipt_image
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"

#: The literal every owner-only press must answer a stranger with.
EXACT_DENIED = "⛔️ این عملیات فقط برای مدیر اصلی (مالک) ربات است."
INVALID_SECTION = "بخش نامعتبر است."
SECTION_DISABLED = "بخش غیرفعال است."
BACK_LABEL = "◀️ بازگشت"
CHANNEL_ID = "-100123456789"

#: The menu entries in the exact order the panel ships them (plus the
#: universal close row while PANEL_LIFECYCLE is on).
MENU: list[tuple[str, str]] = [
    ("📊 آمار و گزارشات مالی", "adm:stats"),
    ("💳 مدیریت درگاه‌ها و کارت‌ها", "adm:gateway"),
    ("🤖 مدیریت کلیدهای AI", "adm:ai"),
    ("👥 مدیریت کاربران و CRM", "adm:crm"),
    ("🩺 سلامت سیستم و خطاها", "adm:health"),
    ("📢 تنظیمات کانال لاگ", "adm:logs"),
]

#: The owner-only runtime switches (``SERVICE_TOGGLES``), rendered after the
#: six sections. Labels carry a live ✅/❌ marker, so the tests match on the
#: prefix and the ``callback_data``.
OWNER_SWITCHES: list[tuple[str, str]] = [
    ("🔴 خاموش‌کردن کل ربات", "adm:bot:toggle"),
    ("🤖 فعال/غیرفعال هوش مصنوعی", "adm:svc:AI_ENABLED"),
    ("🧰 فعال/غیرفعال ابزار فایل", "adm:svc:FILE_TOOLS_ENABLED"),
    ("💳 فعال/غیرفعال پرداخت‌ها", "adm:svc:PAYMENTS_ENABLED"),
]


class Outbox:
    """A recording stand-in for a platform connector (no network, ever)."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.inline: list[tuple[str, str, list]] = []
        self.markups: list[tuple[str, str, dict]] = []
        self.edits: list[tuple[str, int, str, dict | None]] = []
        self.answers: list[tuple[str, str, bool]] = []

    def send_message(self, chat_id: str, text: str) -> dict:
        self.messages.append((str(chat_id), str(text)))
        return {"message_id": 41}

    def send_inline_keyboard(self, chat_id: str, text: str, buttons: list) -> dict:
        self.inline.append((str(chat_id), str(text), buttons))
        return {"message_id": 42}

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.markups.append((str(chat_id), str(text), markup))
        return {"message_id": 43}

    def send_message_with_keyboard(
        self, chat_id: str, text: str, keyboard: list, placeholder: str = ""
    ) -> dict:
        self.messages.append((str(chat_id), str(text)))
        return {"message_id": 44}

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        self.edits.append((str(chat_id), int(message_id), str(text), markup))
        return {"ok": True}

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> dict:
        self.answers.append((str(callback_query_id), str(text), bool(show_alert)))
        return {"ok": True}

    def delete_message(self, chat_id: str, message_id: int) -> dict:
        return {"ok": True}


@pytest.fixture(autouse=True)
def clean_prompts():
    """The prompt store is process-wide — never leak a pending state."""
    panel._PENDING.clear()
    yield
    panel._PENDING.clear()


@pytest.fixture
def env(monkeypatch):
    """Pin the platform, the owner and the bot token for every test."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return monkeypatch


@pytest.fixture
def outbox():
    """Never touch the real platform APIs; record the payloads instead."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    box = Outbox()
    with patch("apps.platforms.telegram.TelegramConnector", return_value=box):
        with patch("apps.platforms.registry.get_connector", return_value=box):
            yield box
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.fixture
def card(env):
    """An active card (a card top-up refuses to exist without one)."""
    return CardInfo.objects.create(
        card_number="6037000000000000",
        card_holder="نویدیا",
        bank_name="ملی",
        is_active=True,
    )


@pytest.fixture
def free_plan(env):
    """The free plan every gift subscription hangs on."""
    return Plan.objects.create(
        code="free", title="رایگان", price=0, duration_days=30, is_default=True
    )


def post_webhook(update: dict):
    """POST one raw Telegram update to the webhook."""
    return Client().post(WEBHOOK, data=json.dumps(update), content_type="application/json")


def text_message(text: str, *, user_id: int = 4242) -> dict:
    """Build a private-text update."""
    return {
        "update_id": 7,
        "message": {
            "message_id": 3,
            "from": {"id": user_id, "first_name": "Amir", "username": "amirx"},
            "chat": {"id": user_id, "type": "private"},
            "date": 1700000000,
            "text": text,
        },
    }


def callback_update(
    data: str,
    *,
    user_id: int,
    message_id: int | None = 42,
    chat_id: int = 77,
    callback_id: str = "cb1",
) -> dict:
    """Build a Telegram ``callback_query`` update (optionally message-less)."""
    callback: dict = {"id": callback_id, "from": {"id": user_id}, "data": data}
    if message_id is not None:
        callback["message"] = {"message_id": message_id, "chat": {"id": chat_id}}
    return {"update_id": 9, "callback_query": callback}


def press(
    data: str,
    *,
    user_id: int | None = None,
    message_id: int | None = 42,
    callback_id: str = "cb1",
) -> None:
    """Press one ``adm:`` button (the owner in the panel chat by default)."""
    post_webhook(
        callback_update(
            data,
            user_id=int(OWNER) if user_id is None else user_id,
            message_id=message_id,
            callback_id=callback_id,
        )
    )


def button_pairs(rows: list) -> list[tuple[str, str]]:
    """Flatten rows of ``(label, data)`` pairs or markup dicts into pairs."""
    pairs: list[tuple[str, str]] = []
    for row in rows or []:
        for button in row:
            if isinstance(button, dict):
                pairs.append((str(button.get("text", "")), str(button.get("callback_data", ""))))
            else:
                pairs.append((str(button[0]), str(button[1])))
    return pairs


def section_pairs(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Keep only the six section buttons (drop switches and the close row)."""
    sections = {(data, label) for label, data in MENU}
    return [(label, data) for label, data in pairs if (data, label) in sections]


def switch_pairs(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Return the owner-only switch rows, stripped of their live state marker.

    The rendered label carries a ``— ✅ فعال`` / ``— ❌ غیرفعال`` suffix, so
    the comparison is made on the label prefix.
    """
    wanted = {data: label for label, data in OWNER_SWITCHES}
    out: list[tuple[str, str]] = []
    for label, data in pairs:
        if data in wanted and label.startswith(wanted[data]):
            out.append((wanted[data], data))
    return out


def markup_pairs(markup: dict | None) -> list[tuple[str, str]]:
    """Flatten an ``InlineKeyboardMarkup`` into ``(label, data)`` pairs."""
    return button_pairs((markup or {}).get("inline_keyboard", []))


def last_edit(outbox) -> tuple[str, dict | None]:
    """Return the ``(text, markup)`` of the most recent in-place edit."""
    _chat_id, _message_id, text, markup = outbox.edits[-1]
    return text, markup


def outbound(outbox) -> list[str]:
    """Every text the panel produced, from any of its four render paths."""
    return (
        [text for _chat, text in outbox.messages]
        + [text for _chat, text, _buttons in outbox.inline]
        + [text for _chat, text, _markup in outbox.markups]
        + [text for _chat, _mid, text, _markup in outbox.edits]
    )


def prompt_key(user_id: str = OWNER) -> str:
    """The ``_PENDING`` key the panel arms for one owner/platform pair."""
    return f"{PLATFORM}:{user_id}"


# --- the menu ---------------------------------------------------------------


def test_the_owner_gets_the_header_and_the_six_glass_buttons(env, outbox):
    """``/admin`` answers the owner with the inline menu, not the reply keyboard."""
    response = post_webhook(text_message("/admin", user_id=int(OWNER)))
    assert response.status_code == 200

    assert outbox.inline, "/admin did not open the inline panel"
    chat_id, body, buttons = outbox.inline[-1]
    assert chat_id == OWNER
    assert body.startswith("👑 پنل مدیریت ارشد")
    assert section_pairs(button_pairs(buttons)) == MENU
    # The owner additionally gets the runtime switches and the close row.
    assert switch_pairs(button_pairs(buttons)) == OWNER_SWITCHES
    assert ("❌ بستن", "adm:close") in button_pairs(buttons)
    # The legacy reply-keyboard menu must not be sent as well.
    assert not any("منوی مدیریت" in text for text in outbound(outbox))


def test_with_the_flag_off_the_owner_keeps_the_legacy_menu(env, outbox):
    """``ADMIN_INLINE=false`` restores the reply-keyboard menu unchanged."""
    env.setitem(FEATURE_FLAGS, "ADMIN_INLINE", False)
    post_webhook(text_message("/admin", user_id=int(OWNER)))

    assert outbox.inline == []
    assert any(text == "منوی مدیریت:" for _chat, text in outbox.messages)
    assert any("🛡 پنل مدیریت" in text for _chat, text in outbox.messages)


def test_a_non_owner_command_is_denied_by_the_legacy_guard(env, outbox):
    """A stranger never sees a menu — they get the shared guard denial."""
    from apps.adminpanel.guards import DENIED as GUARD_DENIED

    post_webhook(text_message("/admin", user_id=4242))

    assert outbox.inline == []
    assert any(text == GUARD_DENIED for _chat, text in outbox.messages)


def test_a_sub_admin_always_gets_the_legacy_menu(env, outbox):
    """Only the owner gets the glass panel; a sub-admin keeps the old menu."""
    AdminService.add_sub_admin(user_id="31337", added_by=OWNER, permissions="", platform=PLATFORM)
    post_webhook(text_message("/admin", user_id=31337))

    assert outbox.inline == []
    assert any(text == "منوی مدیریت:" for _chat, text in outbox.messages)


# --- RBAC -------------------------------------------------------------------


def test_a_non_owner_press_is_denied_and_renders_nothing(env, outbox):
    """The RBAC check runs first: alert only, no edit, no send, no audit."""
    press("adm:stats", user_id=4242)

    assert DENIED == EXACT_DENIED
    assert outbox.answers == [("cb1", EXACT_DENIED, True)]
    assert outbox.edits == []
    assert outbox.inline == []
    assert not AdminAuditLog.objects.exists()


def test_an_unknown_token_is_an_invalid_section_alert(env, outbox):
    """A token nobody armed answers an alert and rewrites nothing."""
    press("adm:does_not_exist")

    assert outbox.answers[-1] == ("cb1", INVALID_SECTION, True)
    assert outbox.edits == []


def test_a_section_behind_a_disabled_flag_is_an_alert(env, outbox):
    """``LOGS=false`` turns the log screen into a modal alert."""
    env.setitem(FEATURE_FLAGS, "LOGS", False)
    press("adm:logs")

    assert outbox.answers[-1] == ("cb1", SECTION_DISABLED, True)
    assert outbox.edits == []


# --- statistics -------------------------------------------------------------


def test_the_stats_screen_reports_the_paid_revenue(env, outbox, card):
    """A settled top-up shows up in the 30-day financial report."""
    topup = TopUpService.create(user_id="4242", amount=77_000, platform=PLATFORM, method="card")
    TopUpService.attach_receipt(
        topup_id=topup.pk,
        user_id="4242",
        filename="receipt.png",
        data=receipt_image(),
        mime_type="image/png",
    )
    TopUpService.approve(topup_id=topup.pk, reviewer=OWNER)

    press("adm:stats")
    text, markup = last_edit(outbox)

    assert text.startswith("📊 آمار و گزارشات مالی")
    assert "77,000" in text
    assert ("🔄 به‌روزرسانی", "adm:stats") in markup_pairs(markup)
    assert (BACK_LABEL, "adm:home") in markup_pairs(markup)


# --- health -----------------------------------------------------------------


def test_the_health_screen_reports_stability_and_cleans(env, outbox):
    """Stable text when clean, a count when errors exist, one toast when cleaned."""
    press("adm:health")
    assert last_edit(outbox)[0] == STABLE_TEXT

    SystemErrorLog.objects.create(source="http", exc_type="RuntimeError", message="boom")
    press("adm:health", callback_id="cb2")
    text, _markup = last_edit(outbox)
    assert "1 مورد ثبت شده" in text

    press("adm:health:clean", callback_id="cb3")
    assert outbox.answers[-1] == ("cb3", "✅ لاگ‌ها پاک شد", False)
    assert SystemErrorLog.objects.count() == 0
    assert last_edit(outbox)[0] == STABLE_TEXT

    row = AdminAuditLog.objects.get(action="health_clean")
    assert row.admin_id == OWNER
    assert row.target_id == "system_error_log"


# --- log channel ------------------------------------------------------------


def test_the_log_channel_toggles_and_takes_the_typed_id(env, outbox):
    """The switch flips with an audit row; the prompt stores a valid id."""
    press("adm:logs:toggle")
    assert channel.settings()["enabled"] is True
    assert "✅ کانال لاگ روشن شد." in last_edit(outbox)[0]
    assert AdminAuditLog.objects.filter(action="logs_cfg").count() == 1

    press("adm:logs:set", callback_id="cb2")
    assert panel._PENDING[prompt_key()] == panel.PROMPT_LOG_CHANNEL
    assert panel.LOG_SET_PROMPT in last_edit(outbox)[0]

    post_webhook(text_message(CHANNEL_ID, user_id=int(OWNER)))
    assert channel.settings()["channel_id"] == CHANNEL_ID
    assert any("✅ شناسه کانال ثبت شد." in text for text in outbound(outbox))
    assert AdminAuditLog.objects.filter(action="logs_cfg").count() == 2
    assert prompt_key() not in panel._PENDING


def test_a_malformed_channel_id_is_refused_and_keeps_the_old_one(env, outbox):
    """A typo answers the shared Persian error and writes nothing."""
    channel.set_settings({"channel_id": CHANNEL_ID}, updated_by=OWNER)
    press("adm:logs:set")
    post_webhook(text_message("not a channel", user_id=int(OWNER)))

    assert any("❌ شناسه کانال قابل ثبت نیست." in text for text in outbound(outbox))
    assert channel.settings()["channel_id"] == CHANNEL_ID
    assert not AdminAuditLog.objects.filter(action="logs_cfg").exists()


# --- AI keys ----------------------------------------------------------------


def test_the_ai_screen_masks_keys_toggles_and_stores_a_new_one(env, outbox):
    """The raw secret never leaves the server; every mutation is audited."""
    from apps.ai.models import AIKey
    from apps.ai.services import create_key

    raw = "sk-live-0123456789abcdefghij"
    key = create_key(label="اصلی", api_key=raw)

    press("adm:ai")
    text, markup = last_edit(outbox)
    assert key.masked in text
    assert raw not in text
    assert (BACK_LABEL, "adm:home") in markup_pairs(markup)

    press(f"adm:ai:tgl:{key.pk}", callback_id="cb2")
    text, _markup = last_edit(outbox)
    assert "غیرفعال ❌" in text
    assert raw not in text
    assert AdminAuditLog.objects.filter(action="ai_key_toggle").exists()

    press("adm:ai:add", callback_id="cb3")
    assert panel._PENDING[prompt_key()] == panel.PROMPT_AI_KEY
    assert panel.ADD_KEY_PROMPT in last_edit(outbox)[0]

    typed = "sk-live-zzzzzzzzzzzzzzzzzzzz"
    post_webhook(text_message(typed, user_id=int(OWNER)))
    assert AIKey.objects.count() == 2
    assert any("✅ کلید ذخیره شد" in text for text in outbound(outbox))
    assert all(raw not in text and typed not in text for text in outbound(outbox))
    assert AdminAuditLog.objects.filter(action="ai_key_add").exists()


# --- CRM --------------------------------------------------------------------


def test_the_crm_finds_a_user_charges_and_gifts(env, outbox, free_plan):
    """Search by prompt, then +50,000 and a 7-day gift — all audited."""
    upsert_from_update({"id": 4242, "first_name": "Amir", "username": "amirx"}, platform=PLATFORM)

    press("adm:crm:find")
    assert panel._PENDING[prompt_key()] == panel.PROMPT_CRM_USER
    assert panel.CRM_FIND_PROMPT in last_edit(outbox)[0]

    post_webhook(text_message("4242", user_id=int(OWNER)))
    text, markup = outbox.markups[-1][1], outbox.markups[-1][2]
    assert "👤 کاربر 4242" in text
    assert "موجودی: 0 ریال" in text
    assert (BACK_LABEL, "adm:home") in markup_pairs(markup)

    press("adm:crm:bal:4242", callback_id="cb3")
    assert WalletService.balance_of(user_id="4242", platform=PLATFORM) == 50_000
    text, _markup = last_edit(outbox)
    assert "✅ ۵۰٬۰۰۰ ریال شارژ شد." in text
    assert "موجودی: 50,000 ریال" in text
    assert AdminAuditLog.objects.filter(action="balance_adj").exists()

    press("adm:crm:gift:4242", callback_id="cb4")
    gifted = Subscription.objects.filter(platform=PLATFORM, user_id="4242", is_active=True).get()
    assert "✅ هدیه ۷ روز اشتراک فعال شد." in last_edit(outbox)[0]
    assert AdminAuditLog.objects.filter(action="gift_plan").exists()
    # The message promises 7 days, so the row must expire in 7 — not in the
    # free plan's own 30.
    from datetime import timedelta

    from django.utils import timezone

    assert gifted.expires_at is not None
    assert gifted.expires_at <= timezone.now() + timedelta(days=7, minutes=1)
    assert gifted.expires_at > timezone.now() + timedelta(days=6)


def test_an_unknown_crm_id_is_a_clean_error_screen(env, outbox, free_plan):
    """A wrong id never raises — it answers a Persian error with a back button."""
    press("adm:crm:bal:9999")

    text, markup = last_edit(outbox)
    assert "پیدا نشد" in text
    assert (BACK_LABEL, "adm:home") in markup_pairs(markup)
    assert not AdminAuditLog.objects.exists()


# --- gateway ----------------------------------------------------------------


def test_switching_the_gateway_is_persisted_and_audited(env, outbox):
    """``adm:gw:zarinpal`` flips the gateway and records the reason."""
    press("adm:gw:zarinpal")

    assert system_config.gateway_settings()["gateway"] == "zarinpal"
    text, _markup = last_edit(outbox)
    assert "✅ درگاه پرداخت روی" in text
    assert panel.GATEWAY_LABELS["zarinpal"] in text

    row = AdminAuditLog.objects.get(action="gateway_cfg")
    assert row.admin_id == OWNER
    assert row.detail["gateway"] == "zarinpal"
    assert row.reason == panel.AUDIT_REASON


def test_the_card_switch_flips_the_card_flag(env, outbox, card):
    """The card-to-card toggle flips ``is_active`` and leaves an audit row."""
    press("adm:gw:card")

    card.refresh_from_db()
    assert card.is_active is False
    assert "✅ کارت به کارت خاموش شد." in last_edit(outbox)[0]
    assert AdminAuditLog.objects.filter(action="card_update").exists()


# --- navigation -------------------------------------------------------------


def test_a_press_edits_in_place_and_falls_back_to_a_new_message(env, outbox):
    """A message id edits the pressed message; without one a new message goes out."""
    press("adm:stats")
    assert outbox.edits and not outbox.inline
    assert outbox.edits[-1][1] == 42

    press("adm:home", message_id=None, callback_id="cb2")
    assert len(outbox.inline) == 1
    chat_id, body, buttons = outbox.inline[-1]
    assert body.startswith("👑 پنل مدیریت ارشد")
    assert section_pairs(button_pairs(buttons)) == MENU
    assert chat_id == ""  # a message-less press carries no chat of its own


def test_every_section_screen_ends_with_the_back_button(env, outbox):
    """Each screen offers ``[◀️ بازگشت] → adm:home`` as its last row."""
    for _label, token in MENU[1:]:
        press(token)
        _text, markup = last_edit(outbox)
        pairs = markup_pairs(markup)
        assert pairs[-1] == (BACK_LABEL, "adm:home"), f"{token} has no back button"


# --- prompt store -----------------------------------------------------------


def test_an_unarmed_message_is_not_swallowed(env, outbox):
    """Nothing armed → the message keeps flowing to the other handlers."""
    assert panel.consume_prompt(platform=PLATFORM, chat_id="77", user_id=OWNER, text="hi") is False
    assert outbox.messages == []


def test_the_prompt_store_is_owner_only(env, outbox):
    """A pending state armed for the owner is never consumed by anybody else."""
    panel.arm_prompt(platform=PLATFORM, user_id=OWNER, state=panel.PROMPT_CRM_USER)

    assert (
        panel.consume_prompt(platform=PLATFORM, chat_id="77", user_id="4242", text="4242") is False
    )
    assert panel._PENDING[prompt_key()] == panel.PROMPT_CRM_USER
    assert outbox.messages == []


def test_an_empty_answer_keeps_the_state_and_a_real_one_clears_it(env, outbox):
    """A typo replies with the empty-text notice; a value is consumed once."""
    panel.arm_prompt(platform=PLATFORM, user_id=OWNER, state=panel.PROMPT_CRM_USER)

    assert panel.consume_prompt(platform=PLATFORM, chat_id="77", user_id=OWNER, text="   ") is True
    assert panel.EMPTY_TEXT_REPLY in [text for _chat, text in outbox.messages]
    assert panel._PENDING[prompt_key()] == panel.PROMPT_CRM_USER

    assert panel.consume_prompt(platform=PLATFORM, chat_id="77", user_id=OWNER, text="4242") is True
    assert prompt_key() not in panel._PENDING
    # The second message is no longer swallowed by a finished prompt.
    assert (
        panel.consume_prompt(platform=PLATFORM, chat_id="77", user_id=OWNER, text="4242") is False
    )


def test_the_flag_off_disables_the_prompt_hook(env, outbox):
    """With ``ADMIN_INLINE`` off the bridge never feeds the panel store."""
    env.setitem(FEATURE_FLAGS, "ADMIN_INLINE", False)
    panel.arm_prompt(platform=PLATFORM, user_id=OWNER, state=panel.PROMPT_LOG_CHANNEL)

    response = post_webhook(text_message(CHANNEL_ID, user_id=int(OWNER)))
    assert response.status_code == 200
    assert panel._PENDING[prompt_key()] == panel.PROMPT_LOG_CHANNEL
    assert channel.settings()["channel_id"] == ""


# --- Issue 2 regression: Telegram admin buttons do nothing ---


def test_admin_add_callback_answers_with_prompt_message(env, outbox):
    """
    Issue 2 fix: When admin add button is pressed, the callback should be
    answered with the prompt message (not an empty string that prevents
    the message from being shown).
    """
    # Press the "add admin" button
    update = callback_update(
        user_id=int(OWNER),
        chat_id="123",
        message_id="999",
        callback_id="cb_add",
        data="apan:admins:add",
    )
    response = post_webhook(update)
    assert response.status_code == 200

    # Find the answer for this callback
    add_answers = [ans for ans in outbox.answers if ans[0] == "cb_add"]
    assert len(add_answers) > 0, "Callback should be answered"

    callback_id, answer_text, is_alert = add_answers[-1]
    # The critical assertion: the answer should contain the prompt text,
    # not be empty. Empty answers prevent Telegram from showing the message.
    assert answer_text == "شناسه عددی کاربر را بفرستید"
    assert is_alert is False


def test_admin_permission_toggle_callback_answers_with_success_message(env, outbox):
    """
    Issue 2 fix: When admin permission toggle is pressed, the callback
    should be answered with the success message.
    """
    # First add an admin
    AdminService.add_sub_admin(user_id="2001", added_by=OWNER, permissions="", platform=PLATFORM)

    # Press the "toggle permission" button
    update = callback_update(
        user_id=int(OWNER),
        chat_id="123",
        message_id="999",
        callback_id="cb_perm",
        data="apan:admins:perm:2001:stats",
    )
    response = post_webhook(update)
    assert response.status_code == 200

    # Find the answer for this callback
    perm_answers = [ans for ans in outbox.answers if ans[0] == "cb_perm"]
    assert len(perm_answers) > 0, "Callback should be answered"

    callback_id, answer_text, is_alert = perm_answers[-1]
    assert "دسترسی" in answer_text  # Should contain success message with "dastorsi"
    assert is_alert is False

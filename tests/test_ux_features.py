"""Support routing, greetings, profile card and WebApp history sync.

Covers the UX/support issues raised together:

* **support** — the reply state survives a worker switch (the bug that silently
  dropped an admin's answer), the professional acknowledgement, and targeted
  routing (off by default: everything reaches the owner);
* **greetings** — owner / admin / user each get their own welcome, and the user
  copy never mentions a slash command;
* **profile** — the ``👤 حساب کاربری`` card shows identity, dates, role,
  subscription, wallet, discounts and loyalty points;
* **history** — the WebApp history renders in one collapsible message and the
  preview can be purged from the chat **without deleting any stored row**.
"""

from __future__ import annotations

import json

import pytest

from apps.bridge import history as hist
from apps.bridge import keyboards as kb
from apps.support import commands as sup
from apps.support.models import SupportTicket

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
USER = 4242


def _post(update: dict):
    from django.test import Client

    return Client().post(
        "/api/v1/bridge/webhooks/telegram/",
        data=json.dumps(update),
        content_type="application/json",
    )


def _message(uid, text, chat=None):
    return {
        "update_id": abs(hash(text)) % 10**6,
        "message": {
            "message_id": abs(hash((uid, text))) % 10**6,
            "from": {"id": int(uid), "first_name": "تست"},
            "chat": {"id": int(chat or uid)},
            "text": text,
        },
    }


def _callback(data, uid, chat=None, message_id=1):
    return {
        "update_id": abs(hash(data)) % 10**6,
        "callback_query": {
            "id": f"cb{abs(hash(data)) % 10**6}",
            "from": {"id": int(uid)},
            "message": {"message_id": message_id, "chat": {"id": int(chat or uid)}},
            "data": data,
        },
    }


class TestSupportReplySurvivesWorkers:
    """The reported bug: ``💬 پاسخ`` lost the answer across gunicorn workers."""

    def test_state_is_persisted_not_just_in_memory(self) -> None:
        sup.set_pending("telegram", USER, f"{sup.PENDING_REPLY}7")
        # Simulate a different worker: the in-memory dict is gone, the DB is not.
        sup._PENDING.clear()
        assert sup.get_pending("telegram", USER) == f"{sup.PENDING_REPLY}7"
        sup.clear_pending("telegram", USER)
        assert sup.get_pending("telegram", USER) is None

    def test_the_reply_button_state_is_persisted(self) -> None:
        ticket = SupportTicket.objects.create(
            user_id=str(USER), platform="telegram", message="سلام"
        )
        sup.set_pending("telegram", OWNER, f"{sup.PENDING_REPLY}{ticket.pk}")
        sup._PENDING.clear()
        assert sup.get_pending("telegram", OWNER) == f"{sup.PENDING_REPLY}{ticket.pk}"
        sup.clear_pending("telegram", OWNER)


class TestSupportAcknowledgement:
    """The polished confirmation replaces the old terse message."""

    def test_the_notice_is_the_specified_wording(self) -> None:
        assert RECEIVED_TEXT == (
            "📩 پیام شما با موفقیت به تیم پشتیبانی ارسال شد. "
            "با توجه به حجم درخواست‌ها، ممکن است پاسخ‌دهی کمی زمان ببرد. "
            "لطفاً صبور باشید؛ به محض بررسی، جواب مستقیم همین‌جا برای شما ارسال خواهد شد."
        )

    def test_filing_a_ticket_answers_with_it(self, monkeypatch) -> None:
        sent: list[tuple[str, str]] = []

        class Handler:
            platform_name = "telegram"

            def send_message(self, chat_id, text, **_):
                sent.append((chat_id, text))

            def send_screen(self, *_a, **_k):
                return None

        sup.set_pending("telegram", str(USER), sup.PENDING_MESSAGE)
        assert sup.handle_support_text(Handler(), str(USER), str(USER), "سلام") is True
        assert any(RECEIVED_TEXT in body for _chat, body in sent)


class TestTargetedRouting:
    """``routing_to_specific_admins`` is off by default."""

    def test_routing_defaults_to_off(self) -> None:
        assert sup.routing_enabled() is False

    def test_disabled_routing_assigns_the_owner(self) -> None:
        assert sup._owner_id("telegram") == OWNER

    def test_the_setting_round_trips(self) -> None:
        assert sup.set_routing(enabled=True, updated_by=OWNER) is True
        assert sup.routing_enabled() is True
        assert sup.set_routing(enabled=False, updated_by=OWNER) is False
        assert sup.routing_enabled() is False

    def test_the_owner_is_always_a_target(self) -> None:
        sup.set_routing(enabled=True)
        targets = sup.admin_targets("telegram")
        assert targets, "the owner must always be selectable"
        assert targets[0][1] == OWNER
        sup.set_routing(enabled=False)


class TestGreetings:
    """One greeting per role, and the user copy is button-first."""

    def test_owner_greeting(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        assert kb.greeting_for(OWNER, "telegram") == kb.GREET_OWNER
        assert "پادشاه من" in kb.GREET_OWNER

    def test_user_greeting_mentions_no_slash_command(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        text = kb.greeting_for(str(USER), "telegram")
        assert text == kb.GREET_USER
        assert "/start" not in text
        assert "/help" not in text
        assert "دکمه" in text

    def test_every_role_greeting_is_distinct(self) -> None:
        assert len({kb.GREET_OWNER, kb.GREET_ADMIN, kb.GREET_USER}) == 3


class TestProfileCard:
    """The ``👤 حساب کاربرי`` card."""

    def test_the_card_shows_the_required_facts(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.users.profile import profile_data, profile_text

        data = profile_data(str(USER), "telegram")
        for key in (
            "user_id",
            "role",
            "today",
            "balance",
            "discount_codes",
            "loyalty_points",
        ):
            assert key in data
        text = profile_text(str(USER), "telegram")
        for label in ("شناسه", "نقش", "امروز", "موجودی کیف پول", "امتیاز وفاداری"):
            assert label in text

    def test_the_owner_role_is_labelled(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.users.profile import role_label

        assert "مدیر ارشد" in role_label(OWNER, "telegram")
        assert "کاربر عادی" in role_label(str(USER), "telegram")


class TestHistorySync:
    """The WebApp history preview obeys the zero-clutter policy."""

    def test_history_is_read_from_the_database(self) -> None:
        from apps.chat.models import ChatMessage

        for i in range(3):
            ChatMessage.objects.create(
                platform="telegram", platform_user_id=str(USER), role="user", content=f"پیام {i}"
            )
        rows = hist.fetch_history(user_id=str(USER), platform="telegram")
        assert [r["text"] for r in rows] == ["پیام 0", "پیام 1", "پیام 2"]

    def test_an_empty_history_says_so_instead_of_failing(self) -> None:
        text = hist.history_text(user_id=str(USER), platform="telegram")
        assert "ثبت نشده" in text

    def test_the_preview_is_one_message_with_purge_and_home(self) -> None:
        rows = hist.history_ikb()["inline_keyboard"]
        labels = [b["text"] for row in rows for b in row]
        assert hist.PURGE_LABEL in labels
        assert "🏠 منوی اصلی" in labels

    def test_purging_the_message_keeps_the_database_intact(self, monkeypatch) -> None:
        from apps.chat.models import ChatMessage

        ChatMessage.objects.create(
            platform="telegram", platform_user_id=str(USER), role="user", content="keep me"
        )
        deleted: list[int] = []

        class Conn:
            def delete_message(self, chat_id, message_id):
                deleted.append(message_id)
                return {}

        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda *_a: Conn())
        assert hist.purge_message("telegram", str(USER), "55") is True
        assert deleted == [55]
        assert ChatMessage.objects.filter(platform_user_id=str(USER)).count() == 1

    def test_the_auto_purge_is_scheduled_ten_minutes_out(self, monkeypatch) -> None:
        timers: list[float] = []

        class FakeTimer:
            def __init__(self, seconds, func):
                timers.append(seconds)

            def start(self):
                return None

            def cancel(self):
                return None

        monkeypatch.setattr(hist, "threading_timer", lambda s, f: FakeTimer(s, f))
        hist.schedule_purge("telegram", "1", 7)
        assert timers == [hist.PREVIEW_TTL_SECONDS]
        assert hist.PREVIEW_TTL_SECONDS == 600


#: The mandated acknowledgement text (imported here for the exact-match test).
RECEIVED_TEXT = sup.RECEIVED


class TestPanelControls:
    """The owner-only panel switches for routing and the channel gate."""

    def test_routing_and_channel_rows_render_for_the_owner(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.adminpanel import panel

        labels = [
            label
            for row in panel.panel_menu_buttons(user_id=OWNER, platform="telegram")
            for label, _ in row
        ]
        assert any("مسیریابی" in r for r in labels)
        assert any("عضویت اجباری" in r for r in labels)

    def test_a_regular_user_sees_none_of_them(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.adminpanel import panel

        labels = [
            label
            for row in panel.panel_menu_buttons(user_id=str(USER), platform="telegram")
            for label, _ in row
        ]
        assert not [r for r in labels if "مسیریابی" in r or "عضویت اجباری" in r]

    def test_the_routing_toggle_flips_and_audits(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.adminpanel import panel
        from apps.adminpanel.models import AdminAuditLog

        panel._routing_toggle(platform="telegram", user_id=OWNER)
        assert sup.routing_enabled() is True
        assert AdminAuditLog.objects.filter(action="support_routing").exists()
        panel._routing_toggle(platform="telegram", user_id=OWNER)
        assert sup.routing_enabled() is False

    def test_the_channel_gate_refuses_to_turn_on_without_a_channel(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        monkeypatch.delenv("FORCE_JOIN_CHANNELS", raising=False)
        from apps.adminpanel import panel
        from apps.core import bot_settings

        bot_settings.set_value(bot_settings.CHANNEL_KEY, "")
        screen = panel._join_toggle(platform="telegram", user_id=OWNER)
        assert screen.alert, "a gate with no channel would lock every user out"

    def test_setting_the_channel_enables_the_gate(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.adminpanel import panel
        from apps.bridge import join_gate
        from apps.core import bot_settings

        bot_settings.set_value(bot_settings.CHANNEL_KEY, "@novia_channel")
        screen = panel._join_toggle(platform="telegram", user_id=OWNER)
        assert not screen.alert
        assert join_gate.required_channels() == ["@novia_channel"]
        assert join_gate.enabled() is True
        # The verify button carries the spec label.
        buttons = join_gate.gate_buttons()["inline_keyboard"]
        labels = [b["text"] for row in buttons for b in row]
        assert "🔄 بررسی عضویت" in labels
        bot_settings.set_value(bot_settings.CHANNEL_KEY, "")
        bot_settings.set_value(bot_settings.MANDATORY_CHANNEL_KEY, "off")


class TestBroadcastAndPurge:
    """Broadcast reaches every known user and is audited; purge is admin-only."""

    def test_recipients_include_users_who_only_chatted(self) -> None:
        from apps.adminpanel.broadcast import recipients
        from apps.chat.models import ChatMessage

        ChatMessage.objects.create(
            platform="telegram", platform_user_id="31337", role="user", content="hi"
        )
        assert "31337" in recipients()

    def test_a_broadcast_sends_to_all_and_writes_an_audit_row(self, monkeypatch) -> None:
        from apps.adminpanel.broadcast import broadcast
        from apps.adminpanel.models import AdminAuditLog
        from apps.chat.models import ChatMessage

        for uid in ("101", "102"):
            ChatMessage.objects.create(
                platform="telegram", platform_user_id=uid, role="user", content="hi"
            )

        sent_to: list[str] = []

        class Conn:
            def send_message(self, chat_id, text, **_):
                sent_to.append(chat_id)

        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda *_a: Conn())
        sent, failed = broadcast(platform="telegram", text="سلام", admin_id="102")
        owner = OWNER
        recipients = [uid for uid in sent_to if uid != owner]
        assert sorted(recipients) == ["101"], "the admin must not message themselves"
        assert owner in sent_to, "the owner is told that a broadcast went out"
        assert (sent, failed) == (1, 0)
        assert AdminAuditLog.objects.filter(action="broadcast").exists()

    def test_recipients_respect_platform_isolation(self) -> None:
        """Recipients on one platform must not leak into another platform's broadcast."""
        from apps.adminpanel.broadcast import recipients
        from apps.chat.models import ChatMessage
        from apps.wallet.models import Wallet

        # Create users on different platforms
        ChatMessage.objects.create(
            platform="telegram", platform_user_id="tg_user_1", role="user", content="hi"
        )
        ChatMessage.objects.create(
            platform="bale", platform_user_id="bl_user_1", role="user", content="hi"
        )
        Wallet.objects.create(platform="telegram", user_id="tg_wallet_1", balance=100)
        Wallet.objects.create(platform="bale", user_id="bl_wallet_1", balance=100)

        tg_recipients = recipients(platform="telegram")
        bale_recipients = recipients(platform="bale")
        all_recipients = recipients()  # no platform filter = union

        # Telegram platform should only see telegram users
        assert "tg_user_1" in tg_recipients
        assert "bl_user_1" not in tg_recipients
        assert "tg_wallet_1" in tg_recipients
        assert "bl_wallet_1" not in tg_recipients

        # Bale platform should only see bale users
        assert "bl_user_1" in bale_recipients
        assert "tg_user_1" not in bale_recipients
        assert "bl_wallet_1" in bale_recipients
        assert "tg_wallet_1" not in bale_recipients

        # Union (no platform) should contain all
        assert set(all_recipients) == {
            "tg_user_1",
            "bl_user_1",
            "tg_wallet_1",
            "bl_wallet_1",
        }

    def test_broadcast_connector_matches_platform(self, monkeypatch) -> None:
        """Broadcast uses the connector for the specified platform."""
        from apps.adminpanel.broadcast import broadcast
        from apps.chat.models import ChatMessage

        ChatMessage.objects.create(
            platform="telegram", platform_user_id="tg_user_1", role="user", content="hi"
        )

        called_platform = {}

        class Conn:
            def send_message(self, chat_id, text, **_):
                pass

        def capture_connector(platform):
            called_platform["platform"] = platform
            return Conn()

        monkeypatch.setattr("apps.platforms.registry.get_connector", capture_connector)
        broadcast(platform="telegram", text="test", admin_id="admin1")
        assert called_platform["platform"] == "telegram"

        called_platform.clear()
        broadcast(platform="bale", text="test", admin_id="admin1")
        assert called_platform["platform"] == "bale"

    def test_only_the_admin_purge_deletes_stored_rows(self) -> None:
        from apps.bridge.history import purge_user_history
        from apps.chat.models import ChatMessage

        for i in range(3):
            ChatMessage.objects.create(
                platform="telegram", platform_user_id=str(USER), role="user", content=str(i)
            )
        assert purge_user_history(user_id=str(USER), platform="telegram") == 3
        assert ChatMessage.objects.filter(platform_user_id=str(USER)).count() == 0


class TestSettingsApiMirrors:
    """The WebApp reads and writes the same store as the panel."""

    def test_current_exposes_every_managed_switch(self) -> None:
        from apps.adminpanel.settings_api import MANAGED_KEYS, current

        data = current()
        for key in MANAGED_KEYS:
            assert key in data
        assert "BOT_ENABLED" in data
        assert "mandatory_channel_username" in data

    def test_the_panel_and_the_api_share_one_store(self) -> None:
        from apps.adminpanel import panel
        from apps.adminpanel.settings_api import current
        from apps.core import bot_settings

        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        # The panel label and the API payload must agree.
        assert current()["AI_ENABLED"]["on"] is False
        assert "❌" in panel._switch_label("x", "svc:AI_ENABLED")
        bot_settings.set_service(bot_settings.AI_KEY, enabled=True)
        assert current()["AI_ENABLED"]["on"] is True

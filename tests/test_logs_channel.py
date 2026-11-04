"""The event log, the Telegram log channel and the inline top-up approvals.

Four boundaries are under test:

* **configuration** — the database beats the environment, malformed channel
  ids are refused, and every mutation is owner-only behind a mandatory
  ``reason`` that lands in the immutable audit log;
* **forwarding** — only the owner's forward of a channel/group post sets the
  channel id *and* flips ``ENABLE_CHANNEL_LOGS`` on (answered with
  ``channel_forward``, proving the text router never saw the forwarded
  caption);
* **dispatch** — events mirror into the channel with severity prefixes, and a
  bot without posting rights degrades to a single ``channel_error`` event
  instead of a broken flow or a dispatch loop;
* **settlement** — the channel card carries the mission's buttons, settling
  rewrites it in place (from the channel *or* the PM), re-presses answer as
  alerts without a second credit, and a plain user is refused with the exact
  denial text.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.test import Client
from django.utils import timezone

from apps.adminpanel.models import AdminAuditLog
from apps.adminpanel.services import AdminService
from apps.adminpanel.webapi import reset_rate_limits
from apps.billing.services import CouponService, PlanService, QuotaError, QuotaService
from apps.core.models import SystemConfig
from apps.core.system_config import ConfigError
from apps.logs import channel
from apps.logs.models import EventLog
from apps.logs.services import ABUSE_THRESHOLD, EventLogService
from apps.payments.commands import NO_ACCESS
from apps.payments.models import CardInfo, TopUp, TopUpStatus
from apps.payments.topup import TopUpService
from apps.subscriptions.models import Subscription
from apps.subscriptions.services import SubscriptionService
from apps.users.services import upsert_from_update
from apps.wallet.services import WalletService
from config.feature_flags import FEATURE_FLAGS
from tests.payment_fixtures import receipt_image
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN, make_init_data

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"
CONFIG_LOGS = "/api/v1/admin/config/logs/"
CARD_ID = "-1007770001"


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
def clean_rate_limits():
    """The admin limiter is per-process — keep every test independent."""
    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
def env(monkeypatch):
    """Pin platform/owner/token and clear the channel's environment fallback."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("ENABLE_CHANNEL_LOGS", raising=False)
    monkeypatch.delenv("LOG_CHANNEL_ID", raising=False)
    return monkeypatch


@pytest.fixture
def outbox():
    """Never touch the real platform APIs; record the payloads instead."""
    box = Outbox()
    with patch("apps.platforms.registry.get_connector", return_value=box):
        yield box


@pytest.fixture
def log_channel(env):
    """An enabled log channel wired to a known id."""
    channel.set_settings({"enabled": True, "channel_id": CARD_ID}, updated_by=OWNER)
    return channel.settings()


@pytest.fixture
def card(env):
    """An active card to pay into (the card-to-card flow requires one)."""
    return CardInfo.objects.create(
        card_number="6037000000000000",
        card_holder="نویدیا",
        bank_name="ملی",
        is_active=True,
    )


@pytest.fixture
def client():
    """A Django test client."""
    return Client()


def balance(user_id: str = "4242") -> int:
    """Return a user's wallet balance (0 when they have no wallet yet)."""
    return WalletService.balance_of(user_id=user_id, platform=PLATFORM)


def owner_get(client, url: str, **params):
    """GET ``url`` as the owner (signed initData header)."""
    return client.get(url, params, HTTP_X_INIT_DATA=make_init_data(int(OWNER)))


def owner_post(client, url: str, payload: dict, user_id: str | None = None):
    """POST ``json`` to ``url`` as the owner (or another signed user)."""
    return client.post(
        url,
        data=json.dumps(payload),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(user_id or OWNER)),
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


def forward_message(*, user_id: int, origin: dict) -> dict:
    """Build an update that forwards a post (Bot API ≥ 7 shape)."""
    update = text_message("پیام کانال", user_id=user_id)
    update["message"]["forward_origin"] = origin
    return update


def channel_origin(title: str = "کانال نویدیا") -> dict:
    """Build a ``forward_origin`` pointing at the target channel."""
    return {
        "type": "channel",
        "chat": {"id": CARD_ID, "type": "channel", "title": title},
        "message_id": 3,
    }


# --- flags ------------------------------------------------------------------


def test_logs_and_error_monitor_flags_ship_enabled():
    """Both new features default to on; disabling is an env decision."""
    assert FEATURE_FLAGS["LOGS"] is True
    assert FEATURE_FLAGS["ERROR_MONITOR"] is True


# --- configuration ----------------------------------------------------------


class TestChannelConfig:
    """The ``log_channel`` section: precedence, validation, persistence."""

    def test_the_channel_starts_off(self, env):
        assert channel.settings() == {"enabled": False, "channel_id": ""}
        assert channel.is_active() is False

    def test_environment_is_the_fallback(self, env):
        env.setenv("ENABLE_CHANNEL_LOGS", "true")
        env.setenv("LOG_CHANNEL_ID", "-100555123456")
        assert channel.settings() == {"enabled": True, "channel_id": "-100555123456"}
        assert channel.is_active() is True

    def test_database_wins_over_environment(self, env):
        channel.set_settings({"enabled": True, "channel_id": CARD_ID}, updated_by=OWNER)
        env.setenv("ENABLE_CHANNEL_LOGS", "false")
        env.setenv("LOG_CHANNEL_ID", "-100111")
        assert channel.settings() == {"enabled": True, "channel_id": CARD_ID}

    def test_a_partial_update_keeps_the_other_key(self, env):
        channel.set_settings({"channel_id": "@noviaops"}, updated_by=OWNER)
        channel.set_settings({"enabled": True}, updated_by=OWNER)
        assert channel.settings() == {"enabled": True, "channel_id": "@noviaops"}

    def test_a_malformed_channel_id_is_refused(self, env):
        with pytest.raises(ConfigError):
            channel.set_settings({"channel_id": "not a channel"}, updated_by=OWNER)
        assert channel.settings()["channel_id"] == ""

    def test_an_unknown_key_is_refused(self, env):
        with pytest.raises(ConfigError):
            channel.set_settings({"carrier_pigeon": True}, updated_by=OWNER)


class TestConfigEndpoint:
    """``/api/v1/admin/config/logs/`` — owner-only, reason-gated, audited."""

    def test_the_owner_reads_the_section(self, env, client):
        body = owner_get(client, CONFIG_LOGS).json()
        assert body["ok"] is True
        assert body["log_channel"] == {"enabled": False, "channel_id": ""}

    def test_anonymous_is_forbidden(self, env, client):
        assert client.get(CONFIG_LOGS).status_code == 403

    def test_a_non_owner_signature_is_forbidden(self, env, client):
        response = client.get(CONFIG_LOGS, HTTP_X_INIT_DATA=make_init_data(555))
        assert response.status_code == 403

    def test_post_without_a_reason_never_touches_the_config(self, env, client):
        response = owner_post(client, CONFIG_LOGS, {"enabled": True, "channel_id": CARD_ID})
        assert response.status_code == 400
        assert "الزامی" in response.json()["error"]
        assert SystemConfig.get_section("log_channel") is None
        assert not AdminAuditLog.objects.filter(action="logs_cfg").exists()

    def test_the_owner_saves_and_the_audit_log_remembers(self, env, client):
        response = owner_post(
            client,
            CONFIG_LOGS,
            {"enabled": True, "channel_id": CARD_ID, "reason": "راه‌اندازی کانال"},
        )
        assert response.status_code == 200
        assert response.json()["log_channel"]["enabled"] is True
        assert channel.settings() == {"enabled": True, "channel_id": CARD_ID}
        row = AdminAuditLog.objects.get(action="logs_cfg")
        assert row.reason == "راه‌اندازی کانال"
        assert row.target_id == "log_channel"

    def test_a_malformed_channel_id_is_a_400(self, env, client):
        response = owner_post(
            client, CONFIG_LOGS, {"channel_id": "nope", "reason": "تست اعتبارسنجی"}
        )
        assert response.status_code == 400
        assert "نامعتبر" in response.json()["error"]
        assert channel.settings()["channel_id"] == ""


# --- forward-to-set ---------------------------------------------------------


class TestForwardedChannelSetup:
    """Forwarding a channel post to the bot sets the id (owner only)."""

    def test_the_owners_forward_configures_and_confirms(self, env, outbox):
        from apps.bridge.commands import TelegramCommandHandler

        with patch.object(TelegramCommandHandler, "send_message") as send:
            response = post_webhook(forward_message(user_id=int(OWNER), origin=channel_origin()))
        assert response.status_code == 200
        assert response.json()["event"] == "channel_forward"
        assert channel.settings() == {"enabled": True, "channel_id": CARD_ID}
        assert any(
            "✅ کانال لاگ ثبت و فعال شد" in str(call.args[1]) for call in send.call_args_list
        )
        audit = AdminAuditLog.objects.get(action="logs_cfg")
        assert audit.target_id == CARD_ID
        assert audit.admin_id == OWNER

    def test_the_legacy_forward_from_chat_shape_is_read(self, env, outbox):
        update = text_message("پیام قدیمی", user_id=int(OWNER))
        update["message"].pop("forward_origin", None)
        update["message"]["forward_from_chat"] = {
            "id": CARD_ID,
            "type": "channel",
            "title": "کانال قدیمی",
        }
        response = post_webhook(update)
        assert response.status_code == 200
        assert response.json()["event"] == "channel_forward"
        assert channel.settings() == {"enabled": True, "channel_id": CARD_ID}

    def test_a_forward_from_anybody_else_is_ignored(self, env, outbox):
        response = post_webhook(forward_message(user_id=555, origin=channel_origin()))
        assert response.status_code == 200
        assert response.json().get("event") != "channel_forward"
        assert channel.settings()["channel_id"] == ""
        assert not AdminAuditLog.objects.filter(action="logs_cfg").exists()

    def test_the_flag_off_skips_the_forward_setup(self, env, outbox):
        env.setitem(FEATURE_FLAGS, "LOGS", False)
        response = post_webhook(forward_message(user_id=int(OWNER), origin=channel_origin()))
        assert response.json().get("event") != "channel_forward"
        assert channel.settings()["channel_id"] == ""

    def test_a_forwarded_private_message_is_not_a_channel(self, env, outbox):
        origin = {"type": "user", "chat": {"id": 555, "type": "private", "first_name": "x"}}
        response = post_webhook(forward_message(user_id=int(OWNER), origin=origin))
        assert response.json().get("event") != "channel_forward"
        assert channel.settings()["channel_id"] == ""


# --- dispatch ---------------------------------------------------------------


class TestEventDispatch:
    """Events reach the channel; failures degrade, never loop or crash."""

    def test_an_event_reaches_the_channel_with_the_handle(self, env, log_channel, outbox):
        row = EventLogService.record(
            event=EventLog.USER_JOINED,
            summary="👋 کاربر جدید: {who}",
            user_id="4242",
            username="amirx",
        )
        assert row is not None
        assert row.dispatched is True
        chat_id, body = outbox.messages[-1]
        assert chat_id == CARD_ID
        assert "@amirx [4242]" in body

    def test_warning_events_carry_the_prefix(self, env, log_channel, outbox):
        EventLogService.record(
            event=EventLog.QUOTA_EXCEEDED,
            summary="سقف مصرف روزانه تمام شد",
            user_id="4242",
            severity="warning",
        )
        assert outbox.messages[-1][1].startswith("⚠️ ")

    def test_dispatch_is_skipped_while_the_channel_is_off(self, env, outbox):
        row = EventLogService.record(event=EventLog.USER_JOINED, summary="x", user_id="4242")
        assert row is not None
        assert row.dispatched is False
        assert outbox.messages == []

    def test_a_posting_failure_degrades_to_one_channel_error(self, env, log_channel):
        broken = MagicMock()
        broken.send_message.side_effect = RuntimeError("bot is not a member")
        with patch("apps.platforms.registry.get_connector", return_value=broken):
            row = EventLogService.record(event=EventLog.USER_JOINED, summary="x", user_id="4242")
        assert row is not None
        assert row.dispatched is False
        # one outbound attempt only — the failure event itself never dispatches
        assert broken.send_message.call_count == 1
        error_row = EventLog.objects.get(event=EventLog.CHANNEL_ERROR)
        assert error_row.dispatched is False
        assert "not a member" in error_row.detail["error"]

    def test_the_flag_off_records_nothing(self, env):
        env.setitem(FEATURE_FLAGS, "LOGS", False)
        assert EventLogService.record(event=EventLog.USER_JOINED, summary="x") is None
        assert EventLog.objects.count() == 0


# --- inline approvals -------------------------------------------------------


def receipt_topup() -> TopUp:
    """Create a card top-up and attach its receipt (status ``RECEIPT``)."""
    topup = TopUpService.create(user_id="4242", amount=50_000, platform=PLATFORM, method="card")
    TopUpService.attach_receipt(
        topup_id=topup.pk,
        user_id="4242",
        filename="receipt.png",
        data=receipt_image(),
        mime_type="image/png",
    )
    topup.refresh_from_db()
    return topup


def press(*, topup_id: int, user_id: str, approve: bool, callback_query_id: str = "cb1") -> None:
    """Press the channel's (or PM's) decision button as ``user_id``."""
    from apps.payments.commands import handle_topup_decision

    handle_topup_decision(
        platform=PLATFORM,
        callback_data=("top:ok:" if approve else "top:no:") + str(topup_id),
        callback_query_id=callback_query_id,
        user_id=user_id,
        chat_id=CARD_ID,
    )


class TestChannelApprovals:
    """The receipt card, its settlement edit and idempotent re-presses."""

    def test_the_receipt_posts_the_decision_card(self, env, log_channel, outbox, card):
        topup = receipt_topup()
        chat_id, body, buttons = outbox.inline[-1]
        assert chat_id == CARD_ID
        assert topup.channel_message_id == "42"
        assert [label for label, _ in buttons] == ["✅ تایید و شارژ", "❌ رد درخواست"]
        assert [data for _, data in buttons] == [f"top:ok:{topup.pk}", f"top:no:{topup.pk}"]
        assert "🔔 درخواست شارژ کیف پول" in body
        assert f"{topup.amount:,}" in body
        assert EventLog.objects.filter(event=EventLog.TOPUP_RECEIPT).exists()

    def test_approval_credits_and_rewrites_the_card(self, env, log_channel, outbox, card):
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id=OWNER, approve=True)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert balance("4242") == 50_000
        chat_id, message_id, body, markup = outbox.edits[-1]
        assert chat_id == CARD_ID
        assert message_id == 42
        assert f"✅ تایید شد توسط {OWNER}" in body
        assert markup == {"inline_keyboard": []}
        assert any("✅ شارژ کیف پول شما تایید شد" in text for _, text in outbox.messages)
        assert outbox.answers[-1][1].startswith("✅")

    def test_rejection_rewrites_the_card_and_alerts_the_user(self, env, log_channel, outbox, card):
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id=OWNER, approve=False)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.REJECTED
        assert balance("4242") == 0
        chat_id, message_id, body, markup = outbox.edits[-1]
        assert chat_id == CARD_ID
        assert message_id == 42
        assert f"❌ رد شد توسط {OWNER}" in body
        assert markup == {"inline_keyboard": []}
        assert any("❌ شارژ کیف پول شما رد شد" in text for _, text in outbox.messages)

    def test_a_settled_press_is_an_alert_and_never_double_credits(
        self, env, log_channel, outbox, card
    ):
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id=OWNER, approve=True)
        edits_after_first = len(outbox.edits)
        press(topup_id=topup.pk, user_id=OWNER, approve=True, callback_query_id="cb2")
        callback_id, answer, alert = outbox.answers[-1]
        assert callback_id == "cb2"
        assert answer.startswith("ℹ️")
        assert alert is True
        assert balance("4242") == 50_000
        assert len(outbox.edits) > edits_after_first
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID

    def test_a_decision_from_the_pm_still_rewrites_the_channel_card(
        self, env, log_channel, outbox, card
    ):
        topup = receipt_topup()
        TopUpService.approve(topup_id=topup.pk, reviewer=OWNER)
        chat_id, message_id, body, _ = outbox.edits[-1]
        assert chat_id == CARD_ID
        assert message_id == 42
        assert f"✅ تایید شد توسط {OWNER}" in body
        assert balance("4242") == 50_000


class TestDecisionRBAC:
    """Owner or payment-review sub-admin — never anybody else."""

    def test_a_plain_user_gets_the_exact_denial(self, env, log_channel, outbox, card):
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id="4242", approve=True)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert balance("4242") == 0
        assert outbox.answers[-1] == ("cb1", NO_ACCESS, True)
        assert not outbox.edits  # the channel card is untouched

    def test_a_payments_sub_admin_may_approve(self, env, log_channel, outbox, card):
        AdminService.add_sub_admin(
            user_id="31337", added_by=OWNER, permissions="payments.manage", platform=PLATFORM
        )
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id="31337", approve=True)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.PAID
        assert balance("4242") == 50_000
        assert "✅ تایید شد توسط 31337" in outbox.edits[-1][2]

    def test_a_sub_admin_without_payment_review_may_not_decide(
        self, env, log_channel, outbox, card
    ):
        AdminService.add_sub_admin(
            user_id="31338", added_by=OWNER, permissions="", platform=PLATFORM
        )
        AdminService.set_permissions(user_id="31338", permissions=["users.view"], platform=PLATFORM)
        topup = receipt_topup()
        press(topup_id=topup.pk, user_id="31338", approve=True)
        topup.refresh_from_db()
        assert topup.status == TopUpStatus.RECEIPT
        assert balance("4242") == 0
        assert outbox.answers[-1][1] == NO_ACCESS


# --- event hooks ------------------------------------------------------------


class TestEventHooks:
    """Every hook the mission requires lands exactly one row."""

    def test_a_new_profile_records_one_join(self, env):
        sender = {"id": "4242", "username": "amirx", "first_name": "Amir"}
        upsert_from_update(sender, platform=PLATFORM)
        row = EventLog.objects.get(event=EventLog.USER_JOINED)
        assert row.username == "amirx"
        assert "@amirx [4242]" in row.summary
        upsert_from_update(sender, platform=PLATFORM)
        assert EventLog.objects.filter(event=EventLog.USER_JOINED).count() == 1

    def test_a_referral_deep_link_is_recorded(self, env, outbox):
        response = post_webhook(text_message("/start ref_summer", user_id=4242))
        assert response.status_code == 200
        row = EventLog.objects.get(event=EventLog.REFERRAL)
        assert row.user_id == "4242"
        assert row.detail["payload"] == "ref_summer"
        assert "لینک دعوت" in row.summary

    def test_plan_activation_is_recorded(self, env):
        plan = PlanService.create(
            code="logplan",
            title="پلن رویداد",
            price=1000,
            duration_days=30,
            actor=OWNER,
            reason="تست رویداد",
        )
        SubscriptionService.activate(user_id="4242", plan=plan, platform=PLATFORM)
        row = EventLog.objects.get(event=EventLog.PLAN_ACTIVATED)
        assert row.user_id == "4242"
        assert row.detail["plan"] == "logplan"

    def test_plan_expiry_is_recorded_exactly_once(self, env):
        plan = PlanService.create(
            code="logexp",
            title="پلن انقضا",
            price=5000,
            duration_days=1,
            actor=OWNER,
            reason="تست انقضا",
        )
        SubscriptionService.activate(user_id="4242", plan=plan, platform=PLATFORM)
        Subscription.objects.filter(platform=PLATFORM, user_id="4242").update(
            expires_at=timezone.now() - timedelta(hours=1)
        )
        SubscriptionService.get(user_id="4242", platform=PLATFORM)
        assert EventLog.objects.filter(event=EventLog.PLAN_EXPIRED).count() == 1
        SubscriptionService.get(user_id="4242", platform=PLATFORM)
        assert EventLog.objects.filter(event=EventLog.PLAN_EXPIRED).count() == 1

    def test_tool_usage_records_the_tool_and_size(self, env):
        plan = PlanService.create(
            code="logtool",
            title="پلن ابزار",
            price=0,
            duration_days=30,
            quotas={"tool_uses_per_day": 5},
            actor=OWNER,
            reason="تست سقف",
        )
        SubscriptionService.activate(user_id="4242", plan=plan, platform=PLATFORM)
        QuotaService.consume(
            user_id="4242",
            platform=PLATFORM,
            scope="tool",
            action="watermark",
            detail={"file_name": "doc.pdf", "size_bytes": 15 * 1024 * 1024},
        )
        row = EventLog.objects.get(event=EventLog.TOOL_USAGE)
        assert "watermark" in row.summary
        assert "15.0MB" in row.summary
        assert "[4242]" in row.summary
        assert row.detail["size_bytes"] == 15 * 1024 * 1024

    def test_quota_refusals_escalate_into_an_abuse_alert(self, env):
        plan = PlanService.create(
            code="logcap",
            title="پلن سقف",
            price=0,
            duration_days=30,
            quotas={"tool_uses_per_day": 1},
            actor=OWNER,
            reason="تست عبور از سقف",
        )
        SubscriptionService.activate(user_id="4242", plan=plan, platform=PLATFORM)
        QuotaService.consume(user_id="4242", platform=PLATFORM, scope="tool", action="pdf")
        for _ in range(ABUSE_THRESHOLD):
            with pytest.raises(QuotaError):
                QuotaService.consume(user_id="4242", platform=PLATFORM, scope="tool", action="pdf")
        refusals = EventLog.objects.filter(event=EventLog.QUOTA_EXCEEDED)
        assert refusals.filter(severity="warning").count() == ABUSE_THRESHOLD - 1
        assert refusals.filter(severity="alert").count() == 1
        assert refusals.get(severity="alert").detail["abuse"] is True

    def test_wallet_credit_is_recorded(self, env):
        WalletService.deposit(
            user_id="4242", amount=5_000, platform=PLATFORM, description="شارژ دستی"
        )
        row = EventLog.objects.get(event=EventLog.WALLET_CREDIT)
        assert row.detail["amount"] == 5_000
        assert "5,000" in row.summary

    def test_coupon_redemption_is_recorded(self, env):
        CouponService.create(
            code="log10",
            value=10,
            kind="percent",
            title="تست",
            actor=OWNER,
            reason="تست لاگ",
        )
        CouponService.consume(code="log10", user_id="4242", platform=PLATFORM, amount=1_000)
        row = EventLog.objects.get(event=EventLog.COUPON_REDEEMED)
        assert row.detail["code"] == "log10"
        assert row.ref_id == "log10"
        assert "1,000" in row.summary

    def test_topup_attempt_is_recorded(self, env, card):
        topup = TopUpService.create(user_id="4242", amount=50_000, platform=PLATFORM, method="card")
        row = EventLog.objects.get(event=EventLog.TOPUP_ATTEMPT)
        assert row.detail["amount"] == 50_000
        assert row.detail["method"] == "card"
        assert row.ref_id == str(topup.pk)
        assert "50,000" in row.summary

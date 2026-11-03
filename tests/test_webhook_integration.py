"""End-to-end webhook tests: a Telegram update goes in, a Persian reply comes out.

These tests exercise the real routing (webhook view → command handler → service →
DB) with only the outbound network call mocked.
"""

import json
from unittest.mock import patch

import pytest
from django.http import HttpResponse

from apps.adminpanel.models import AdminRole, AdminUser
from apps.adminpanel.services import AdminService
from apps.payments.models import InvoiceStatus, Payment
from apps.subscriptions.models import Plan
from apps.subscriptions.services import SubscriptionService
from apps.wallet.services import WalletService

pytestmark = pytest.mark.django_db

MAIN = "1008962574"
URL = "/api/v1/bridge/webhooks/telegram/"

#: Every command the bot exposes, with a sample argument list.
COMMANDS: list[tuple[str, str]] = [
    ("/start", ""),
    ("/help", ""),
    ("/about", ""),
    ("/status", ""),
    ("/files", ""),
    ("/wallet", ""),
    ("/history", ""),
    ("/plans", ""),
    ("/my_subscription", ""),
    ("/cancel_subscription", ""),
    ("/extract", ""),
    ("/wordcount", "یک دو سه"),
    ("/upper", "hello"),
    ("/lower", "HELLO"),
    ("/trim", "a   b"),
    ("/count", "aXbX"),
    ("/dedupe", "a\na"),
    ("/convert", "pdf"),
    ("/ocr", ""),
    ("/merge", ""),
    ("/split", "1"),
    ("/compress", ""),
    ("/nonsense", ""),
]


def text_update(text: str, user_id: str = "1000", chat_id: int = 77) -> dict:
    """Build a Bale text-message update."""
    return {
        "message": {
            "message_id": 1,
            "text": text,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": int(user_id)},
        }
    }


def post(update: dict, secret: str = "") -> "HttpResponse":
    """POST an update to the Telegram webhook, optionally with the secret header.

    Telegram sends its shared secret in ``X-Telegram-Bot-Api-Secret-Token``.
    """
    client = self_client()
    headers = {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": secret} if secret else {}
    return client.post(URL, data=json.dumps(update), content_type="application/json", **headers)


def self_client() -> "object":
    """Return a Django test client."""
    from django.test import Client

    return Client()


def sent_messages() -> list[str]:
    """Return every message the bot tried to send during the last call."""
    return list(SENT.get_all("text"))


class Outbox:
    """Collects outbound messages instead of calling Bale."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.invoices: list[dict] = []
        self.uploads: list[dict] = []
        self.markups: list[dict] = []
        self.edits: list[dict] = []

    def send_message(self, chat_id: str, text: str) -> dict:
        self.messages.append((str(chat_id), text))
        return {"message_id": len(self.messages)}

    def send_message_with_keyboard(self, chat_id: str, text: str, keyboard) -> dict:
        self.messages.append((str(chat_id), text))
        return {"message_id": len(self.messages)}

    def send_inline_keyboard(self, chat_id: str, text: str, buttons) -> dict:
        self.messages.append((str(chat_id), text))
        return {"message_id": len(self.messages)}

    def send_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.messages.append((str(chat_id), text))
        self.markups.append(markup)
        return {"message_id": len(self.messages)}

    #: The nav router calls this name; both must record the markup.
    send_message_with_markup = send_with_markup

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        self.edits.append(
            {"chat_id": str(chat_id), "message_id": message_id, "text": text, "markup": markup}
        )
        return {"message_id": message_id}

    def edit_message_reply_markup(self, chat_id: str, message_id: int, markup: dict) -> dict:
        self.edits.append(
            {"chat_id": str(chat_id), "message_id": message_id, "text": None, "markup": markup}
        )
        return {"message_id": message_id}

    def send_invoice(self, **kwargs) -> dict:
        self.invoices.append(kwargs)
        return {"message_id": 99}

    def answer_pre_checkout_query(self, **kwargs) -> bool:
        self.invoices.append(kwargs)
        return kwargs.get("ok", True)

    def upload_file(self, file, target_chat_ref: str, caption: str = "") -> dict:
        self.uploads.append({"filename": file.filename, "caption": caption})
        return {"message_id": 100}

    def download_file(self, file_ref: str):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content=b"hello", filename="a.txt", mime_type="text/plain")

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> dict:
        self.messages.append(("cb", text))
        return {"ok": True}


#: Module-level outbox used by the patches below.
SENT = Outbox()


@pytest.fixture(autouse=True)
def telegram_as_active_platform(monkeypatch):
    """This suite drives the Telegram webhook with the Telegram admin id."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", MAIN)


@pytest.fixture
def outbox() -> Outbox:
    """Fresh outbound collector for each test."""
    SENT.messages.clear()
    SENT.invoices.clear()
    SENT.uploads.clear()
    SENT.markups.clear()
    SENT.edits.clear()
    return SENT


@pytest.fixture(autouse=True)
def patch_connector():
    """Never touch the real Bale API in tests.

    The command handler builds its connector in ``BaleCommandHandler.__init__``
    and the handler registry caches it, so we clear the cache and patch the
    connector class itself — that covers every outbound call.
    """
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    with patch("apps.platforms.bale.BaleConnector", return_value=SENT):
        with patch("apps.platforms.telegram.TelegramConnector", return_value=SENT):
            with patch("apps.platforms.registry.get_connector", return_value=SENT):
                yield
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.mark.parametrize("command,argument", COMMANDS)
def test_every_command_answers(command: str, argument: str, outbox) -> None:
    """Every command answers with a message and returns HTTP 200."""
    response = post(text_update(f"{command} {argument}".strip()))
    assert response.status_code == 200
    assert outbox.messages, f"{command} produced no reply"


def test_healthz() -> None:
    """The health endpoint is open and reports ok."""
    response = self_client().get("/api/v1/bridge/healthz/")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.parametrize("path", ["/health", "/health/", "/healthz/"])
def test_root_health_paths(path: str) -> None:
    """Tunnel health probes (Pinggy) get a plain 200 at the root path."""
    from unittest.mock import MagicMock

    from django.urls import resolve

    from apps.bridge.views import health_check

    assert resolve(path).func is health_check
    response = health_check(MagicMock())
    assert response.status_code == 200
    assert json.loads(response.content) == {"status": "ok"}


def test_unknown_command_is_answered(outbox) -> None:
    response = post(text_update("/nonsense"))
    assert response.status_code == 200
    assert "شناخته نشد" in outbox.messages[0][1]


def test_webhook_requires_secret(monkeypatch) -> None:
    """A wrong secret is rejected with 401."""
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret")
    response = post(text_update("/start"), secret="wrong")
    assert response.status_code == 401


def test_webhook_accepts_valid_secret(monkeypatch, outbox) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret")
    response = post(text_update("/start"), secret="s3cret")
    assert response.status_code == 200


def test_ai_command_graceful_without_key(monkeypatch, outbox) -> None:
    """/ask never crashes when AI_API_KEY is missing."""
    monkeypatch.delenv("AI_API_KEY", raising=False)
    post(text_update("/ask سلام"))
    assert "در حال راه‌اندازی" in outbox.messages[0][1]


def test_subscribe_graceful_without_token(monkeypatch, outbox) -> None:
    """/subscribe never crashes when BALE_PROVIDER_TOKEN is missing."""
    monkeypatch.setenv("PAYMENT_MODE", "bale")
    monkeypatch.delenv("BALE_PROVIDER_TOKEN", raising=False)
    post(text_update("/subscribe pro"))
    assert "در حال راه‌اندازی" in outbox.messages[0][1]


def test_wallet_flow_through_webhook(outbox) -> None:
    """Deposit then read the balance back over the webhook."""
    AdminUser.objects.create(user_id=MAIN, platform="telegram", role=AdminRole.MAIN)
    post(text_update("/deposit 2000 15000 شارژ تست", user_id=MAIN))
    assert "✅" in outbox.messages[-1][1]
    outbox.messages.clear()
    post(text_update("/wallet", user_id="2000"))
    assert "15,000" in outbox.messages[-1][1]
    assert WalletService.balance_of(user_id="2000") == 15000


def test_admin_denied_over_webhook(outbox) -> None:
    """A normal user cannot open the admin panel."""
    post(text_update("/admin", user_id="5555"))
    assert "دسترسی" in outbox.messages[0][1]


def test_admin_menu_over_webhook(outbox) -> None:
    """The main admin gets the menu, and a pressed label opens a section."""
    AdminUser.objects.create(user_id=MAIN, platform="telegram", role=AdminRole.MAIN)
    post(text_update("/admin", user_id=MAIN))
    assert "پنل مدیریت" in outbox.messages[0][1]
    outbox.messages.clear()
    post(text_update("📊 آمار", user_id=MAIN))
    assert "آمار کلی" in outbox.messages[0][1]


def test_free_plan_activation_flow(monkeypatch, outbox) -> None:
    """/subscribe free activates the subscription immediately."""
    monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_PROVIDER_TOKEN", "tok")
    SubscriptionService.seed_default_plans()
    post(text_update("/subscribe free", user_id="3000"))
    assert "فعال شد" in outbox.messages[0][1]
    assert SubscriptionService.get(user_id="3000") is not None


def test_paid_plan_sends_invoice(monkeypatch, outbox) -> None:
    """/subscribe pro creates a pending invoice in the legacy wallet mode."""
    monkeypatch.setenv("PAYMENT_MODE", "bale")
    monkeypatch.setenv("BALE_PROVIDER_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_PROVIDER_TOKEN", "tok")
    Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
    post(text_update("/subscribe pro", user_id="3001"))
    assert Payment.objects.filter(user_id="3001", status=InvoiceStatus.PENDING).count() == 1
    assert outbox.invoices and outbox.invoices[0]["provider_token"] == "tok"


def test_pre_checkout_over_webhook(outbox) -> None:
    """A pre_checkout_query update is answered and the invoice approved."""
    payment = Payment.objects.create(
        platform="telegram",
        user_id="3002",
        plan_code="pro",
        title="پلن",
        payload="sub:pro:3002:aa",
        amount=1000,
    )
    response = post(
        {
            "pre_checkout_query": {
                "id": "q1",
                "from": {"id": 3002},
                "currency": "IRR",
                "total_amount": 1000,
                "invoice_payload": payment.payload,
            }
        }
    )
    assert response.status_code == 200
    assert response.json()["event"] == "pre_checkout"
    assert outbox.invoices[-1]["ok"] is True


def test_pre_checkout_rejects_tampered_amount(outbox) -> None:
    """A mismatching amount is rejected."""
    payment = Payment.objects.create(
        platform="telegram",
        user_id="3003",
        plan_code="pro",
        title="پلن",
        payload="sub:pro:3003:bb",
        amount=1000,
    )
    post(
        {
            "pre_checkout_query": {
                "id": "q2",
                "from": {"id": 3003},
                "total_amount": 1,
                "invoice_payload": payment.payload,
            }
        }
    )
    assert outbox.invoices[-1]["ok"] is False


def test_successful_payment_activates_subscription(outbox) -> None:
    """A successful_payment update activates the plan and notifies the user."""
    Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
    payment = Payment.objects.create(
        platform="telegram",
        user_id="3004",
        plan_code="pro",
        title="پلن",
        payload="sub:pro:3004:cc",
        amount=50000,
    )
    response = post(
        {
            "message": {
                "message_id": 5,
                "chat": {"id": 3004},
                "from": {"id": 3004},
                "successful_payment": {
                    "currency": "IRR",
                    "total_amount": 50000,
                    "invoice_payload": payment.payload,
                    "telegram_payment_charge_id": "c1",
                    "provider_payment_charge_id": "t1",
                },
            }
        }
    )
    assert response.json()["event"] == "successful_payment"
    payment.refresh_from_db()
    assert payment.status == InvoiceStatus.PAID
    assert SubscriptionService.get(user_id="3004") is not None
    assert any("فعال شد" in text for _, text in outbox.messages)


def test_duplicate_payment_is_not_double_activated(outbox) -> None:
    """Sending the same successful_payment twice does not break anything."""
    Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
    payment = Payment.objects.create(
        platform="telegram",
        user_id="3005",
        plan_code="pro",
        title="پلن",
        payload="sub:pro:3005:dd",
        amount=50000,
    )
    update = {
        "message": {
            "message_id": 5,
            "chat": {"id": 3005},
            "from": {"id": 3005},
            "successful_payment": {
                "total_amount": 50000,
                "invoice_payload": payment.payload,
                "telegram_payment_charge_id": "c1",
            },
        }
    }
    post(update)
    first_expiry = SubscriptionService.get(user_id="3005").expires_at
    outbox.messages.clear()
    post(update)
    assert SubscriptionService.get(user_id="3005").expires_at == first_expiry


def test_unknown_payment_payload_is_ignored(outbox) -> None:
    """An invoice payload we do not know never crashes the webhook."""
    response = post(
        {
            "message": {
                "message_id": 5,
                "chat": {"id": 3006},
                "from": {"id": 3006},
                "successful_payment": {
                    "total_amount": 10,
                    "invoice_payload": "sub:ghost:9:zz",
                },
            }
        }
    )
    assert response.status_code == 200


def test_document_upload_over_webhook(outbox) -> None:
    """A document update with a pending action is processed."""
    from apps.files.commands import PendingActionStore

    post(text_update("/extract", user_id="3007"))
    response = post(
        {
            "message": {
                "message_id": 6,
                "chat": {"id": 3007},
                "from": {"id": 3007},
                "document": {"file_id": "abc", "file_name": "a.txt"},
            }
        }
    )
    assert response.json()["event"] == "document"
    assert any("استخراج شد" in text for _, text in outbox.messages)
    PendingActionStore.clear("telegram", "1")


def test_approval_callback_over_webhook(outbox) -> None:
    """Pressing [✅ تایید] runs the queued critical action."""
    from apps.adminpanel.models import CriticalAction, PendingApproval
    from apps.subscriptions.models import Plan

    Plan.objects.create(code="tmp", title="موقت", price=100)
    approval = PendingApproval.objects.create(
        action=CriticalAction.PLAN_DELETE,
        requested_by="7777",
        platform="telegram",
        description="حذف پلن",
        payload={"code": "tmp"},
    )
    response = post(
        {
            "callback_query": {
                "id": "cb1",
                "from": {"id": int(MAIN)},
                "data": f"appr:ok:{approval.pk}",
                "message": {"chat": {"id": int(MAIN)}},
            }
        }
    )
    assert response.json()["event"] == "callback"
    approval.refresh_from_db()
    assert approval.status == "approved"
    assert not Plan.objects.filter(code="tmp").exists()


def test_sub_admin_critical_action_needs_approval(outbox) -> None:
    """Pricing is owner-only: a sub-admin's plan deletion is refused outright."""
    from apps.adminpanel.models import CriticalAction, PendingApproval
    from apps.subscriptions.models import Plan

    AdminService.add_sub_admin(
        user_id="8888", added_by=MAIN, permissions="plans", platform="telegram"
    )
    Plan.objects.create(code="keep", title="نگه‌دار", price=100)
    post(text_update("/admin_plan_delete keep", user_id="8888"))
    # No approval is queued any more — the boundary is hard, not "ask later".
    assert PendingApproval.objects.filter(action=CriticalAction.PLAN_DELETE).count() == 0
    assert Plan.objects.filter(code="keep").exists()


class TestResilience:
    """The webhook must always answer 200 and never crash the process."""

    def test_outbound_failure_does_not_500(self, monkeypatch, outbox) -> None:
        """An invalid/expired token (404 from Bale) must not break the webhook."""
        from apps.platforms.bale import BaleConnector

        def boom(*args, **kwargs):
            raise RuntimeError("404 Client Error for sendMessage")

        monkeypatch.setattr(BaleConnector, "send_message", boom)
        response = post(text_update("/start"))
        assert response.status_code == 200

    def test_unknown_command_does_not_500(self, outbox) -> None:
        response = post(text_update("/does_not_exist"))
        assert response.status_code == 200

    def test_malformed_update_does_not_500(self, outbox) -> None:
        """Garbage payloads return 200 instead of a 500."""
        for payload in ({}, {"message": None}, {"message": {"text": None}}, {"foo": "bar"}):
            response = post(payload)
            assert response.status_code == 200

    def test_unknown_callback_data_does_not_500(self, outbox) -> None:
        response = post(
            {
                "callback_query": {
                    "id": "cb",
                    "from": {"id": 1},
                    "data": "unknown:zzz",
                    "message": {"chat": {"id": 1}},
                }
            }
        )
        assert response.status_code == 200

    def test_non_admin_commands_are_refused(self, outbox) -> None:
        """/admin* from a normal user is refused, not executed."""
        for command in (
            "/admin_user_info 900",
            "/admin_discount x 10",
            "/admin_plan_create c t 1 30",
            "/admin_plan_delete c",
            "/admin_broadcast سلام",
            "/deposit 900 100",
        ):
            outbox.messages.clear()
            response = post(text_update(command, user_id="4242"))
            assert response.status_code == 200
            assert "دسترسی" in outbox.messages[0][1]

    def test_count_command_uses_the_needle(self, outbox) -> None:
        """``/count <needle> <text>`` counts the needle, not spaces."""
        post(text_update("/count X aXbXc", user_id="4300"))
        assert "«X»: 2 بار" in outbox.messages[0][1]

    def test_count_waits_for_text(self, outbox) -> None:
        """``/count X`` then a message counts X inside it."""
        post(text_update("/count X", user_id="4301"))
        assert "متنی که می‌خواهید" in outbox.messages[0][1]
        outbox.messages.clear()
        post(
            {
                "message": {
                    "text": "aXbXc",
                    "chat": {"id": 4301},
                    "from": {"id": 4301},
                }
            }
        )
        assert "«X»: 2 بار" in outbox.messages[0][1]

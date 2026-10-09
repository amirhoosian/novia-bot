"""Tests for the Telegram webhook endpoint and registration command."""

import json
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db

URL = "/api/v1/bridge/webhooks/telegram/"
HEALTH = "/api/v1/bridge/telegram_healthz/"

UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "from": {"id": 1008962574, "first_name": "amir"},
        "chat": {"id": 1008962574, "type": "private"},
        "date": 1700000000,
        "text": "/start",
    },
}


class Outbox:
    """Records everything the bot tries to send."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.markups: list[dict] = []
        self.edits: list[str] = []

    def send_message(self, chat_id, text):
        self.messages.append(text)
        return {"message_id": 1}

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        return "1"

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        self.markups.append(markup)
        return {"message_id": 1}

    def send_with_markup(self, chat_id, text, markup):
        return self.send_message_with_markup(chat_id, text, markup)

    def send_inline_keyboard(self, chat_id, text, buttons):
        self.messages.append(text)
        return {"message_id": 1}

    def send_message_with_keyboard(self, chat_id, text, keyboard):
        self.messages.append(text)
        return {"message_id": 1}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        return {"message_id": message_id}

    def answer_callback_query(self, callback_query_id, text=""):
        return {"ok": True}

    def download_file(self, file_ref):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content=b"x", filename="a.txt", mime_type="text/plain")

    def upload_file(self, file, target_chat_ref, caption=""):
        return {"message_id": 1}


@pytest.fixture
def outbox():
    """Fresh outbox with the Telegram connector stubbed in."""
    box = Outbox()
    with patch("apps.platforms.telegram.TelegramConnector", return_value=box):
        with patch("apps.platforms.registry.get_connector", return_value=box):
            from apps.bridge import commands as bridge_commands

            bridge_commands._COMMAND_HANDLERS.clear()
            yield box
            bridge_commands._COMMAND_HANDLERS.clear()


def post(update, **extra):
    """POST an update to the Telegram webhook."""
    from django.test import Client

    return Client().post(URL, data=json.dumps(update), content_type="application/json", **extra)


class TestEndpoint:
    """The webhook accepts Telegram updates."""

    def test_healthz(self) -> None:
        from django.test import Client

        body = Client().get(HEALTH).json()
        assert body["status"] == "ok"
        assert body["platform"] == "telegram"

    def test_healthz_reports_admin(self) -> None:
        from django.test import Client

        assert Client().get(HEALTH).json()["admin_user_id"]

    def test_start_command_is_answered(self, outbox) -> None:
        response = post(UPDATE)
        assert response.status_code == 200
        assert outbox.messages, "no reply was sent"

    def test_reply_goes_to_the_telegram_chat(self, outbox) -> None:
        post(UPDATE)
        assert outbox.messages

    def test_secret_is_enforced(self, monkeypatch, outbox) -> None:
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "topsecret")
        assert post(UPDATE).status_code == 401

    def test_valid_telegram_secret_header_is_accepted(self, monkeypatch, outbox) -> None:
        """Telegram sends X-Telegram-Bot-Api-Secret-Token, not X-Webhook-Secret."""
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "topsecret")
        response = post(UPDATE, HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="topsecret")
        assert response.status_code == 200

    def test_bale_style_header_is_rejected(self, monkeypatch, outbox) -> None:
        """The old header must not authenticate a Telegram request."""
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "topsecret")
        assert post(UPDATE, HTTP_X_WEBHOOK_SECRET="topsecret").status_code == 401

    def test_malformed_update_does_not_500(self, outbox) -> None:
        for payload in ({}, {"message": None}, {"foo": "bar"}):
            assert post(payload).status_code == 200

    def test_callback_query_is_routed(self, outbox) -> None:
        response = post(
            {
                "update_id": 2,
                "callback_query": {
                    "id": "cb1",
                    "from": {"id": 1008962574},
                    "data": "nav:home",
                    "message": {"chat": {"id": 1008962574}, "message_id": 5},
                },
            }
        )
        assert response.status_code == 200


    def test_admin_panel_prompt_first_reply_handled(self, outbox, monkeypatch):
        """Test that regular admin panel prompts work correctly with first reply.

        Tests the complete flow:
        1. Admin clicks a callback button that requires text input (e.g., add admin)
        2. Bot sends a visible prompt message
        3. Admin sends first reply
        4. Operation executes exactly once
        5. Second message doesn't trigger the same operation
        """
        from apps.adminpanel.admin_panel import has_prompt
        from apps.adminpanel.services import AdminService

        # Enable admin panel feature
        monkeypatch.setenv("ADMIN_PANEL", "true")
        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")

        # Create a regular admin with admin management permission
        AdminService.ensure_main_admin("telegram")
        AdminService.add_sub_admin(
            user_id="55555",
            added_by="1008962574",
            permissions="admins.manage",
            platform="telegram"
        )

        # Step 1: Admin clicks "Add Admin" button (callback: apan:admins:add)
        callback_update = {
            "update_id": 100,
            "callback_query": {
                "id": "cb_123",
                "from": {"id": "55555", "first_name": "TestAdmin"},
                "message": {
                    "message_id": 10,
                    "chat": {"id": "11111", "type": "private"}
                },
                "data": "apan:admins:add",
                "chat_instance": "chat_11111"
            }
        }

        response = post(callback_update)
        assert response.status_code == 200

        # Verify visible prompt message was sent (not just callback answer)
        assert len(outbox.messages) >= 1
        prompt_found = any("لطفاً شناسهٔ عددی کاربر را ارسال کنید" in msg for msg in outbox.messages)
        assert prompt_found, "Bot should send visible prompt asking for user ID"

        # Verify prompt was armed
        assert has_prompt("telegram", "55555"), "Prompt should be armed after button click"

        # Clear outbox for next step
        outbox.messages.clear()

        # Step 2: Admin sends FIRST reply with user ID
        text_update = {
            "update_id": 101,
            "message": {
                "message_id": 11,
                "from": {"id": "55555", "first_name": "TestAdmin"},
                "chat": {"id": "11111", "type": "private"},
                "date": 1700000000,
                "text": "99999"  # The user ID to add as admin
            }
        }

        response = post(text_update)
        assert response.status_code == 200

        # Verify the reply was processed (admin addition attempted)
        # The exact response depends on whether user 99999 exists, but
        # we should see some response indicating the prompt was consumed
        assert len(outbox.messages) >= 1

        # Verify prompt was consumed
        assert not has_prompt("telegram", "55555"), "Prompt should be consumed after first reply"

        # Clear outbox again
        outbox.messages.clear()

        # Step 3: Send another text message - should NOT trigger the same operation
        text_update_2 = {
            "update_id": 102,
            "message": {
                "message_id": 12,
                "from": {"id": "55555", "first_name": "TestAdmin"},
                "chat": {"id": "11111", "type": "private"},
                "date": 1700000001,
                "text": "99999"  # Same text
            }
        }

        response = post(text_update_2)
        assert response.status_code == 200

        # The prompt was consumed, so this message should NOT trigger
        # the admin add flow again (it might go to other handlers or be ignored)
        # Key assertion: no prompt message asking for user ID again
        repeat_prompt = any("لطفاً شناسهٔ عددی کاربر را ارسال کنید" in msg for msg in outbox.messages)
        assert not repeat_prompt, "Prompt should be consumed - second message should not trigger it again"


class TestRegisterCommand:
    """register_telegram_webhook."""

    @pytest.fixture(autouse=True)
    def token(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
        monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)

    def test_missing_token_raises(self, monkeypatch) -> None:
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        with pytest.raises(CommandError):
            call_command("register_telegram_webhook", "https://x.com")

    def test_registers_with_appended_path(self) -> None:
        post = MagicMock()
        post.return_value.json.return_value = {"ok": True, "result": True}
        get = MagicMock()
        get.return_value.json.return_value = {"ok": True, "result": {"url": "u"}}
        with patch("requests.post", post):
            with patch("requests.get", get):
                call_command("register_telegram_webhook", "https://x.com")
        body = post.call_args_list[0][1]["json"]
        assert body["url"] == "https://x.com/api/v1/bridge/webhooks/telegram/"
        assert "setWebhook" in post.call_args_list[0][0][0]

    def test_full_url_is_not_doubled(self) -> None:
        post = MagicMock()
        post.return_value.json.return_value = {"ok": True, "result": True}
        get = MagicMock()
        get.return_value.json.return_value = {"ok": True, "result": {}}
        with patch("requests.post", post):
            with patch("requests.get", get):
                call_command(
                    "register_telegram_webhook",
                    "https://x.com/api/v1/bridge/webhooks/telegram/",
                )
        assert post.call_args_list[0][1]["json"]["url"].count("webhooks/telegram") == 1

    def test_drop_pending_flag(self) -> None:
        post = MagicMock()
        post.return_value.json.return_value = {"ok": True, "result": True}
        get = MagicMock()
        get.return_value.json.return_value = {"ok": True, "result": {}}
        with patch("requests.post", post):
            with patch("requests.get", get):
                call_command("register_telegram_webhook", "https://x.com", "--drop-pending")
        assert post.call_args_list[0][1]["json"]["drop_pending_updates"] is True

    def test_secret_token_is_attached_and_sanitised(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "bad chars!@#")
        post = MagicMock()
        post.return_value.json.return_value = {"ok": True, "result": True}
        get = MagicMock()
        get.return_value.json.return_value = {"ok": True, "result": {}}
        with patch("requests.post", post):
            with patch("requests.get", get):
                call_command("register_telegram_webhook", "https://x.com")
        secret = post.call_args_list[0][1]["json"]["secret_token"]
        assert secret and all(c.isalnum() or c in "_-" for c in secret)

    def test_status_only(self) -> None:
        get = MagicMock()
        get.return_value.json.return_value = {
            "ok": True,
            "result": {"url": "https://y/", "pending_update_count": 3},
        }
        with patch("requests.get", get):
            call_command("register_telegram_webhook", "--status")
        assert "getWebhookInfo" in get.call_args[0][0]

    def test_delete_webhook(self) -> None:
        post = MagicMock()
        post.return_value.json.return_value = {"ok": True, "result": True}
        get = MagicMock()
        get.return_value.json.return_value = {"ok": True, "result": {}}
        with patch("requests.post", post):
            with patch("requests.get", get):
                call_command("register_telegram_webhook", "--delete")
        assert "deleteWebhook" in post.call_args[0][0]

    def test_rejected_registration_raises(self) -> None:
        post = MagicMock()
        post.return_value.json.return_value = {"ok": False, "description": "bad url"}
        with patch("requests.post", post):
            with pytest.raises(CommandError):
                call_command("register_telegram_webhook", "https://x.com")

    def test_network_error_raises_command_error(self) -> None:
        import requests as rq

        with patch("requests.post", side_effect=rq.ConnectionError("no net")):
            with pytest.raises(CommandError):
                call_command("register_telegram_webhook", "https://x.com")


class TestAdminIdentity:
    """The admin id must be per-platform (Bale and Telegram ids differ)."""

    def test_platform_specific_admin_ids(self, monkeypatch) -> None:
        from apps.core.permissions import main_admin_id

        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")
        assert main_admin_id("telegram") == "1008962574"
        assert main_admin_id("bale") == "259162804"

    def test_bale_id_is_not_admin_on_telegram(self, monkeypatch) -> None:
        from apps.core.permissions import is_main_admin

        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")
        assert not is_main_admin("259162804", "telegram")
        assert is_main_admin("1008962574", "telegram")

    def test_default_platform_is_telegram(self, monkeypatch) -> None:
        from apps.core.permissions import default_platform

        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        assert default_platform() == "telegram"

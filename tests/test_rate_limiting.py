"""RATE_LIMITING — the per-user sliding window in front of webhook and AI.

Boundaries under test:

* **limiter** — one window per scope, hits expire, the hour window is separate
  from the minute one, and the owner is never throttled;
* **notice** — the Persian notice reaches the user's private message once per
  cooldown window (never once per request);
* **webhook** — a flood answers ``429`` while the normal updates still work,
  and payments are never throttled;
* **AI** — the gateway refuses with the shared notice before any provider call;
* **flag** — ``FEATURE_RATE_LIMITING=false`` disables all of it.

The file-tool half of the flag lives in
``tests/files/test_file_tools_suite.py`` (it needs the file-test fixtures).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.test import Client, override_settings

from apps.core import ratelimit

pytestmark = pytest.mark.django_db

USER = "424242"
URL = "/api/v1/bridge/webhooks/telegram/"


def text_update(text: str = "سلام", user_id: str = USER) -> dict:
    """Build a Telegram text-message update for ``user_id``.

    Args:
        text: Message body.
        user_id: Sender id (the identity the limiter counts).

    Returns:
        The update payload.
    """
    return {
        "message": {
            "message_id": 1,
            "text": text,
            "chat": {"id": int(user_id), "type": "private"},
            "from": {"id": int(user_id)},
        }
    }


def post(update: dict):
    """POST an update to the webhook.

    Args:
        update: The payload.

    Returns:
        The Django test response.
    """
    return Client().post(URL, data=json.dumps(update), content_type="application/json")


class TestLimiter:
    """The sliding window itself."""

    def test_the_window_allows_up_to_the_limit_then_refuses(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 3
        settings.RATE_LIMIT_PER_HOUR = 100
        for _ in range(3):
            assert ratelimit.check("webhook", "telegram:1").allowed is True
        refused = ratelimit.check("webhook", "telegram:1")
        assert refused.allowed is False
        assert refused.retry_after > 0

    def test_every_key_has_its_own_window(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_HOUR = 100
        assert ratelimit.check("webhook", "telegram:1").allowed is True
        assert ratelimit.check("webhook", "telegram:2").allowed is True
        assert ratelimit.check("webhook", "telegram:1").allowed is False

    def test_scopes_do_not_share_a_window(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_HOUR = 100
        settings.AI_RATE_LIMIT_PER_MIN = 1
        settings.FILE_RATE_LIMIT_PER_MIN = 1
        assert ratelimit.check("file", "telegram:1").allowed is True
        assert ratelimit.check("ai", "telegram:1").allowed is True

    def test_hits_leave_the_window(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 2
        settings.RATE_LIMIT_PER_HOUR = 100
        assert ratelimit.check("webhook", "telegram:1").allowed is True
        assert ratelimit.check("webhook", "telegram:1").allowed is True
        assert ratelimit.check("webhook", "telegram:1").allowed is False
        # Empty every window by hand: the next attempt is allowed again.
        for bucket in ratelimit.LIMITER._hits.values():
            bucket.clear()
        assert ratelimit.check("webhook", "telegram:1").allowed is True

    def test_the_hour_window_answers_separately(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 100
        settings.RATE_LIMIT_PER_HOUR = 2
        assert ratelimit.check("webhook", "telegram:1").allowed is True
        assert ratelimit.check("webhook", "telegram:1").allowed is True
        assert ratelimit.check("webhook", "telegram:1").allowed is False

    def test_the_owner_is_never_throttled(self, settings, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "999")
        settings.RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_HOUR = 1
        key = ratelimit.key_for("telegram", "999")
        assert ratelimit.is_exempt(key) is True
        for _ in range(5):
            assert ratelimit.check("webhook", key).allowed is True

    def test_an_unknown_scope_is_never_throttled(self) -> None:
        assert ratelimit.check("nope", "telegram:1").allowed is True

    def test_the_notice_is_deduplicated(self) -> None:
        assert ratelimit.notice_due("webhook", "telegram:7") is True
        assert ratelimit.notice_due("webhook", "telegram:7") is False

    def test_the_flag_switches_the_limiter_off(self, monkeypatch) -> None:
        monkeypatch.setitem(ratelimit.FEATURE_FLAGS, "RATE_LIMITING", False)
        with override_settings(RATE_LIMIT_PER_MIN=1, RATE_LIMIT_PER_HOUR=1):
            for _ in range(5):
                assert ratelimit.check("webhook", "telegram:1").allowed is True
            assert ratelimit.notice_due("webhook", "telegram:1") is False


class TestWebhookThrottle:
    """The webhook answers 429 and the user gets the notice in their PM."""

    def test_a_flood_is_refused_with_the_persian_notice(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 2
        settings.RATE_LIMIT_PER_HOUR = 100
        sent: list[tuple[str, str]] = []
        with patch(
            "apps.bridge.views.BasePlatformWebhookAPIView._notify",
            side_effect=lambda platform, chat_id, text: sent.append((chat_id, text)),
        ):
            first = post(text_update("/help"))
            second = post(text_update("/help"))
            third = post(text_update("/help"))

        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["event"] == "rate_limited"
        assert ratelimit.NOTICE in third.json()["detail"]
        assert (str(USER), ratelimit.NOTICE) in sent

    def test_the_notice_is_sent_once_per_window(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_HOUR = 100
        sent: list[tuple[str, str]] = []
        with patch(
            "apps.bridge.views.BasePlatformWebhookAPIView._notify",
            side_effect=lambda platform, chat_id, text: sent.append((chat_id, text)),
        ):
            codes = [post(text_update("/help")).status_code for _ in range(4)]

        assert codes.count(429) == 3
        assert len(sent) == 1, "the notice must not become a flood of its own"

    def test_payments_are_never_throttled(self, settings) -> None:
        settings.RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_HOUR = 1
        assert post(text_update("/help")).status_code == 200
        invoice = {
            "pre_checkout_query": {
                "id": "1",
                "from": {"id": int(USER)},
                "invoice_payload": "p",
            }
        }
        # The window is spent, yet a payment update is still handled.
        assert post(invoice).status_code == 200


class TestAiThrottle:
    """The gateway refuses a throttled user before any provider call."""

    def test_the_gateway_raises_the_shared_notice(self, settings) -> None:
        settings.AI_RATE_LIMIT_PER_MIN = 1
        settings.RATE_LIMIT_PER_MIN = 100
        settings.RATE_LIMIT_PER_HOUR = 100
        from apps.ai.services import AIRateLimited, chat
        from services.ai import AIMessage

        with patch("services.ai.AIService.chat") as provider:
            provider.return_value.content = "سلام"
            chat([AIMessage(role="user", content="سلام")], user_id="55", platform="telegram")
            with pytest.raises(AIRateLimited) as err:
                chat(
                    [AIMessage(role="user", content="سلام")],
                    user_id="55",
                    platform="telegram",
                )
        assert str(err.value) == ratelimit.NOTICE
        assert provider.call_count == 1, "the throttled call reached the provider"


@pytest.mark.parametrize("scope", ["webhook", "ai", "file"])
def test_every_scope_has_a_window(scope: str) -> None:
    """All three throttled surfaces are declared with at least one limit."""
    assert ratelimit._SCOPE_LIMITS.get(scope), f"{scope} is not throttled"

"""WEBHOOK_STRICT — 400 for a bad update, 503 for a transient failure.

Boundaries under test:

* **classification** — client errors, transient DB/service failures and plain
  bugs are told apart by :func:`apps.core.errors.classify_webhook_error`;
* **strict answers** — ``400`` / ``503`` / ``200`` respectively, every failure
  recorded in the error monitor first;
* **flag** — ``FEATURE_WEBHOOK_STRICT=false`` restores the always-``200``
  behaviour, so a retry storm can never start on a bug;
* **secret** — a wrong shared secret is still a plain ``401``.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.db import OperationalError
from django.test import Client

from apps.core.errors import classify_webhook_error

pytestmark = pytest.mark.django_db

URL = "/api/v1/bridge/webhooks/telegram/"


def update(text: str = "/help", user_id: int = 1234) -> dict:
    """Build a Telegram text update.

    Args:
        text: Message body.
        user_id: Sender id.

    Returns:
        The update payload.
    """
    return {
        "message": {
            "message_id": 1,
            "text": text,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id},
        }
    }


def post(payload: dict, **headers):
    """POST an update to the webhook.

    Args:
        payload: The update body.
        **headers: Extra HTTP headers (e.g. the shared secret).

    Returns:
        The Django test response.
    """
    return Client().post(URL, data=json.dumps(payload), content_type="application/json", **headers)


class TestClassification:
    """The three kinds of webhook failure."""

    @pytest.mark.parametrize(
        "exc",
        [
            json.JSONDecodeError("bad", "", 0),
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
        ],
    )
    def test_malformed_payloads_are_client_errors(self, exc: Exception) -> None:
        assert classify_webhook_error(exc) == "client"

    def test_a_validation_error_is_a_client_error(self) -> None:
        from rest_framework.exceptions import ValidationError

        assert classify_webhook_error(ValidationError("bad")) == "client"

    def test_a_database_timeout_is_transient(self) -> None:
        assert classify_webhook_error(OperationalError("database is locked")) == "transient"

    def test_a_network_timeout_is_transient(self) -> None:
        assert classify_webhook_error(TimeoutError("timed out")) == "transient"
        assert classify_webhook_error(ConnectionResetError("reset")) == "transient"

    def test_a_provider_5xx_is_transient(self) -> None:
        import httpx

        response = httpx.Response(503, request=httpx.Request("POST", "https://api.telegram.org"))
        assert classify_webhook_error(
            httpx.HTTPStatusError("", request=None, response=response)
        ) == ("transient")

    def test_a_bug_stays_internal(self) -> None:
        assert classify_webhook_error(RuntimeError("boom")) == "internal"


class TestStrictAnswers:
    """What the platform actually receives."""

    def _failing(self, exc: Exception):
        """POST an update whose dispatch raises ``exc``.

        Args:
            exc: The exception the dispatcher must raise.

        Returns:
            The Django test response.
        """
        with patch(
            "apps.bridge.views.BasePlatformWebhookAPIView._dispatch",
            side_effect=exc,
        ):
            return post(update())

    def test_a_transient_drop_answers_503_so_the_platform_retries(self) -> None:
        response = self._failing(OperationalError("server closed the connection"))
        assert response.status_code == 503
        assert response.json()["retry"] is True
        assert response["Retry-After"] == "5"

    def test_a_client_error_answers_400(self) -> None:
        response = self._failing(json.JSONDecodeError("bad", "", 0))
        assert response.status_code == 400
        assert response.json()["error"] == "bad_request"

    def test_an_internal_bug_still_answers_200(self) -> None:
        """A defect must never spin the platform's retry loop."""
        response = self._failing(RuntimeError("boom"))
        assert response.status_code == 200
        assert response.json() == {"ok": True, "error": "handled"}

    def test_every_failure_is_recorded_first(self) -> None:
        with patch("apps.core.errors.record_error") as record:
            self._failing(OperationalError("locked"))
        webhook_rows = [
            call for call in record.call_args_list if call.kwargs.get("source") == "webhook"
        ]
        assert len(webhook_rows) == 1, "the exception never reached the error monitor"
        assert isinstance(webhook_rows[0].kwargs["exc"], OperationalError)

    def test_the_flag_off_restores_always_200(self, monkeypatch) -> None:
        from apps.bridge import views

        monkeypatch.setitem(views.FEATURE_FLAGS, "WEBHOOK_STRICT", False)
        response = self._failing(OperationalError("locked"))
        assert response.status_code == 200
        assert response.json() == {"ok": True, "error": "handled"}

    def test_a_wrong_secret_is_still_401(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "apps.bridge.views.TelegramWebhookAPIView._is_authorized", lambda self, r: False
        )
        response = post(update(), HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="nope")
        assert response.status_code == 401

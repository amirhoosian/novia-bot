"""The system error monitor: interception, persistence and the owner's report.

Three properties must hold:

* **nothing escapes** — the middleware, the ``got_request_exception`` signal
  and the bot's own command/callback/webhook routers all funnel into
  ``SystemErrorLog`` with endpoint, actor and traceback context;
* **nothing breaks** — the flag off means no rows, the reporter swallows its
  own failures, and the webhook still answers ``200`` after an internal
  explosion;
* **the report is exact** — ``/health_errors`` replies with the stable text
  verbatim when the table is empty and a concise counted summary when not,
  and only the owner ever sees it.
"""

from __future__ import annotations

import json
import re
from unittest.mock import patch

import pytest
from django.core.signals import got_request_exception
from django.http import HttpResponse
from django.test import Client, RequestFactory

from apps.core.errors import (
    STABLE_TEXT,
    ErrorCaptureMiddleware,
    connect_signals,
    format_health_report,
    handle_health_errors,
    record_error,
)
from apps.core.models import SystemErrorLog
from config.feature_flags import FEATURE_FLAGS
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"


class FakeHandler:
    """Minimal command handler capturing outbound messages."""

    platform_name = PLATFORM

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_message(self, chat_id: str, text: str) -> None:
        """Record one outgoing message."""
        self.sent.append((str(chat_id), str(text)))


@pytest.fixture
def env(monkeypatch):
    """Pin platform, owner id and bot token (permission lookups need them)."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return monkeypatch


# --- record_error -----------------------------------------------------------


class TestRecordError:
    """The shared sink: context in, a row out, never a raise."""

    def test_the_row_carries_the_full_context(self):
        returned = record_error(
            source="command",
            endpoint="/status",
            exc=RuntimeError("boom"),
            user_id="4242",
            platform=PLATFORM,
            context={"command": "/status"},
        )
        assert returned is not None
        stored = SystemErrorLog.objects.get()
        assert stored.source == "command"
        assert stored.endpoint == "/status"
        assert stored.exc_type == "RuntimeError"
        assert stored.message == "boom"
        assert stored.user_id == "4242"
        assert stored.trace_id
        assert "RuntimeError" in stored.traceback
        assert stored.context["command"] == "/status"

    def test_the_flag_off_records_nothing(self, env):
        env.setitem(FEATURE_FLAGS, "ERROR_MONITOR", False)
        result = record_error(source="http", endpoint="/x", exc=RuntimeError("x"))
        assert result is None
        assert SystemErrorLog.objects.count() == 0

    def test_records_from_one_request_share_a_trace_id(self):
        def inner(request):
            record_error(source="command", endpoint="/a", exc=ValueError("one"))
            record_error(source="command", endpoint="/b", exc=ValueError("two"))
            return HttpResponse("ok")

        ErrorCaptureMiddleware(inner)(RequestFactory().get("/"))
        assert SystemErrorLog.objects.count() == 2
        assert SystemErrorLog.objects.values("trace_id").distinct().count() == 1


# --- middleware -------------------------------------------------------------


class TestMiddleware:
    """Trace id for every request, a row for anything that smells like a 5xx."""

    def test_a_successful_request_records_nothing(self):
        mw = ErrorCaptureMiddleware(lambda request: HttpResponse("fine"))
        response = mw(RequestFactory().get("/api/v1/health"))
        assert response.status_code == 200
        assert SystemErrorLog.objects.count() == 0

    def test_a_leaked_exception_is_recorded_and_reraised(self):
        def explode(request):
            raise RuntimeError("leak")

        with pytest.raises(RuntimeError):
            ErrorCaptureMiddleware(explode)(RequestFactory().get("/api/v1/boom"))
        stored = SystemErrorLog.objects.get()
        assert stored.source == "middleware"
        assert stored.severity == "critical"
        assert stored.exc_type == "RuntimeError"
        assert stored.endpoint == "GET /api/v1/boom"

    def test_an_unexplained_500_is_recorded(self):
        mw = ErrorCaptureMiddleware(lambda request: HttpResponse("boom", status=500))
        response = mw(RequestFactory().post("/api/v1/y"))
        assert response.status_code == 500
        stored = SystemErrorLog.objects.get()
        assert stored.source == "http"
        assert stored.endpoint == "POST /api/v1/y"
        assert stored.message == "HTTP 500"

    def test_a_500_already_explained_downstream_is_not_counted_twice(self):
        def inner(request):
            record_error(source="http", endpoint="POST /api/v1/z", exc=RuntimeError("boom"))
            return HttpResponse("boom", status=500)

        ErrorCaptureMiddleware(inner)(RequestFactory().get("/"))
        assert SystemErrorLog.objects.count() == 1


# --- the uncaught-exception signal ------------------------------------------


class TestSignalCapture:
    """A view exception reaches the table through Django's own signal."""

    def test_the_request_exception_signal_lands_a_row(self, env):
        env.setitem(FEATURE_FLAGS, "ERROR_MONITOR", True)
        connect_signals()  # idempotent; the flag governs the subscription
        request = RequestFactory().get("/api/v1/boom")
        try:
            raise KeyError("missing")
        except KeyError:
            got_request_exception.send(sender=None, request=request)
        stored = SystemErrorLog.objects.get()
        assert stored.exc_type == "KeyError"
        assert stored.source == "http"
        assert stored.endpoint == "GET /api/v1/boom"
        assert "KeyError" in stored.traceback


# --- the report -------------------------------------------------------------


class TestReport:
    """``format_health_report``: exact stable text, or a counted summary."""

    def test_the_empty_report_is_the_exact_stable_text(self):
        assert SystemErrorLog.objects.count() == 0
        assert format_health_report() == STABLE_TEXT
        assert format_health_report() == "✅ تمامی سیستم‌ها پایدار هستند و هیچ خطایی ثبت نشده است."

    def test_the_summary_counts_types_severity_and_time(self):
        record_error(source="command", endpoint="/ask", exc=RuntimeError("boom"))
        record_error(source="command", endpoint="/ask", exc=RuntimeError("boom again"))
        record_error(source="callback", endpoint="top:ok:5", exc=ValueError("bad press"))
        text = format_health_report()
        assert "3 مورد" in text
        assert "RuntimeError ×2" in text
        assert "ValueError ×1" in text
        assert "command:/ask" in text
        assert "callback:top:ok:5" in text
        assert "🔴" in text
        assert "boom again" in text
        assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", text)


# --- the owner's command ----------------------------------------------------


class TestHealthErrorsCommand:
    """Registered, owner-only, and honest about the table's contents."""

    def test_it_is_registered_in_the_admin_panel(self):
        from apps.adminpanel.commands import ADMIN_COMMANDS

        assert ADMIN_COMMANDS.get("/health_errors") is handle_health_errors

    def test_a_non_owner_is_refused(self, env):
        handler = FakeHandler()
        handle_health_errors(handler, "777", "4242")
        assert handler.sent == [("777", "⛔️ فقط مدیر اصلی به این دسترسی دارد.")]

    def test_the_owner_sees_the_stable_text_when_all_is_well(self, env):
        handler = FakeHandler()
        handle_health_errors(handler, "777", OWNER)
        assert handler.sent[0][1] == STABLE_TEXT

    def test_the_owner_sees_the_summary_once_errors_exist(self, env):
        record_error(source="command", endpoint="/status", exc=RuntimeError("boom"))
        handler = FakeHandler()
        handle_health_errors(handler, "777", OWNER)
        assert "خطاهای سیستم" in handler.sent[0][1]
        assert "RuntimeError" in handler.sent[0][1]


# --- the bot's own routers --------------------------------------------------


class TestBotRouters:
    """Command, callback and webhook failures land with their context."""

    def test_a_raising_command_is_recorded_by_the_router(self, env):
        from apps.bridge.commands import TelegramCommandHandler, handle_command

        with patch.object(
            TelegramCommandHandler, "handle_status", side_effect=RuntimeError("status exploded")
        ):
            with patch.object(TelegramCommandHandler, "send_message") as send:
                handled = handle_command(PLATFORM, "4242", "4242", "/status")
        assert handled is True
        assert send.called  # the user still got an apology
        stored = SystemErrorLog.objects.get(source="command")
        assert stored.exc_type == "RuntimeError"
        assert stored.endpoint == "/status"
        assert stored.user_id == "4242"
        assert stored.context["command"] == "/status"

    def test_a_raising_callback_is_recorded_by_the_dispatcher(self, env):
        from apps.bridge.callbacks import dispatch_callback, register_callback

        def boom(**_kwargs):
            raise RuntimeError("press exploded")

        register_callback("zz:boom:", boom)
        handled = dispatch_callback(
            platform=PLATFORM,
            callback_data="zz:boom:1",
            callback_query_id="cb9",
            user_id="4242",
            chat_id="4242",
        )
        assert handled is True
        stored = SystemErrorLog.objects.get(source="callback")
        assert stored.exc_type == "RuntimeError"
        assert stored.endpoint == "zz:boom:"
        assert stored.context["callback_data"] == "zz:boom:1"

    def test_the_webhook_safety_net_records_and_still_answers_200(self, env):
        from apps.bridge.views import TelegramWebhookAPIView

        update = {
            "update_id": 31,
            "message": {
                "message_id": 9,
                "from": {"id": 4242, "first_name": "Amir"},
                "chat": {"id": 4242, "type": "private"},
                "date": 1700000000,
                "text": "/status",
            },
        }
        with patch.object(
            TelegramWebhookAPIView, "_dispatch", side_effect=RuntimeError("pipeline down")
        ):
            response = Client().post(
                WEBHOOK, data=json.dumps(update), content_type="application/json"
            )
        assert response.status_code == 200
        assert response.json().get("error") == "handled"
        stored = SystemErrorLog.objects.get(source="webhook")
        assert stored.exc_type == "RuntimeError"
        assert stored.endpoint.endswith("/webhooks/telegram/")
        assert stored.context["platform"] == PLATFORM

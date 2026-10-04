"""PANEL_LIFECYCLE — the single-active-panel FSM and the zero-clutter rules.

Boundaries under test:

* **record** — a rendered screen carrying ``❌ بستن`` enters the FSM; content
  (an AI answer) deliberately does not;
* **rule A** — a reply-keyboard press deletes the alive panel *before* the
  new interface is sent; an ordinary message leaves it alone;
* **rule B** — ``user:close`` / ``adm:close`` answer the press, delete the
  message and forget the row (a message-less press stays graceful);
* **rule C** — a multi-step AI task shows the transient status line and
  removes it once the answer lands: never a leftover line, never a bare
  spinner;
* **fallback** — a platform that cannot delete keeps the legacy strip, and
  the flag-off branch stays byte-identical to the legacy behaviour.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.bridge import uistate
from apps.bridge.commands import BaleCommandHandler
from config.feature_flags import FEATURE_FLAGS
from tests.test_user_dashboards import Outbox, post, text_message

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"
#: The main admin of the telegram platform (``TELEGRAM_ADMIN_USER_ID``).
OWNER = 1
#: In a private chat the chat id equals the user id — keep them equal here.
USER = 4242


@pytest.fixture
def env(monkeypatch):
    """Pin the platform, the main admin and the bot token."""
    from apps.bridge import commands as bridge_commands

    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", str(OWNER))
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
    with patch("apps.platforms.telegram.TelegramConnector", return_value=box):
        with patch("apps.platforms.registry.get_connector", return_value=box):
            yield box
    bridge_commands._COMMAND_HANDLERS.clear()


def callback_update(
    data: str,
    *,
    user_id: int = USER,
    message_id: int | None = 42,
    callback_id: str = "cb1",
) -> dict:
    """Build a ``callback_query`` update (chat id = user id, as in a PM)."""
    callback: dict = {"id": callback_id, "from": {"id": user_id}, "data": data}
    if message_id is not None:
        callback["message"] = {"message_id": message_id, "chat": {"id": user_id}}
    return {"update_id": 9, "callback_query": callback}


def press(data: str, *, user_id: int = USER, message_id: int | None = 42) -> dict:
    """Press one inline button as ``user_id``."""
    return post(callback_update(data, user_id=user_id, message_id=message_id))


def close_markup(callback_data: str = "user:close") -> dict:
    """A markup that makes a screen a *panel*."""
    return {"inline_keyboard": [[{"text": "❌ بستن", "callback_data": callback_data}]]}


def plain_markup() -> dict:
    """Content markup without a close button (an AI answer, a receipt)."""
    return {"inline_keyboard": [[{"text": "🏠 منو", "callback_data": "nav:home"}]]}


# --- record -------------------------------------------------------------------


class TestRecord:
    """Only closeable screens enter the FSM — content must survive."""

    def test_a_closeable_panel_enters_the_fsm(self, env, outbox) -> None:
        press("user:wallet")

        assert uistate.last_inline("telegram", str(USER)) == "42"

    def test_content_without_close_is_not_a_panel(self, env) -> None:
        uistate.remember_render("telegram", "9", "43", plain_markup())

        assert uistate.last_inline("telegram", "9") == ""

    def test_both_close_datas_count(self, env) -> None:
        uistate.remember_render("telegram", "9", "44", close_markup("adm:close"))
        assert uistate.last_inline("telegram", "9") == "44"

    def test_flag_off_records_nothing(self, env, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "PANEL_LIFECYCLE", False)

        uistate.remember_render("telegram", "9", "45", close_markup())
        assert uistate.last_inline("telegram", "9") == ""

    def test_forget_only_if_keeps_a_newer_panel(self, env) -> None:
        uistate.remember("telegram", "9", "42")

        uistate.forget("telegram", "9", only_if="41")
        assert uistate.last_inline("telegram", "9") == "42"

        uistate.forget("telegram", "9", only_if="42")
        assert uistate.last_inline("telegram", "9") == ""


# --- rule A: a reply key retires the alive panel ------------------------------


class TestRuleA:
    """Pressing a reply key deletes the old panel before the new screen."""

    def test_a_reply_key_deletes_the_alive_panel_first(self, env, outbox) -> None:
        press("user:wallet")
        panel_id = uistate.last_inline("telegram", str(USER))
        assert panel_id, "the dashboard panel was not recorded"

        response = post(text_message("📦 خرید اشتراک و پلن‌ها", user_id=USER))
        assert response.status_code == 200

        assert panel_id in outbox.deletes, "the old panel outlived the reply-key press"
        new_panel = uistate.last_inline("telegram", str(USER))
        assert new_panel and new_panel != panel_id, "the new screen was not recorded"

    def test_a_plain_message_leaves_the_panel_alone(self, env, outbox) -> None:
        press("user:wallet")
        panel_id = uistate.last_inline("telegram", str(USER))

        response = post(text_message("سلام", user_id=USER))
        assert response.status_code == 200

        assert panel_id not in outbox.deletes, "a chat message killed the panel"
        assert uistate.last_inline("telegram", str(USER)) == panel_id

    def test_a_late_press_with_no_recorded_panel_is_graceful(self, env, outbox) -> None:
        response = post(text_message("💳 کیف پول من", user_id=USER))

        assert response.status_code == 200
        assert outbox.markups, "the wallet dashboard did not render"
        assert not outbox.deletes, "a stale id was deleted anyway"


# --- rule B: the universal close ---------------------------------------------


class TestRuleB:
    """``❌ بستن`` answers, deletes and forgets — both prefixes."""

    def test_user_close_deletes_the_panel_and_forgets_the_row(self, env, outbox) -> None:
        press("user:wallet")
        assert uistate.last_inline("telegram", str(USER)) == "42"

        response = press("user:close")
        assert response.status_code == 200
        assert response.json()["event"] == "callback"

        assert "42" in outbox.deletes
        assert outbox.answers[-1] == ("cb1", "", False), "the spinner was left spinning"
        assert uistate.last_inline("telegram", str(USER)) == ""

    def test_close_without_a_message_id_stays_graceful(self, env, outbox) -> None:
        response = press("user:close", message_id=None)

        assert response.status_code == 200
        assert response.json()["event"] == "callback"
        assert outbox.answers[-1] == ("cb1", "", False)

    def test_adm_close_deletes_the_admin_panel(self, env, outbox) -> None:
        response = post(text_message("/admin", user_id=OWNER))
        assert response.status_code == 200
        assert outbox.inline, "/admin did not open the inline panel"
        panel_id = uistate.last_inline("telegram", str(OWNER))
        assert panel_id, "the admin panel was not recorded"

        response = press("adm:close", user_id=OWNER, message_id=int(panel_id))
        assert response.status_code == 200

        assert str(panel_id) in outbox.deletes
        assert uistate.last_inline("telegram", str(OWNER)) == ""

    def test_a_stranger_cannot_close_the_admin_panel(self, env, outbox) -> None:
        post(text_message("/admin", user_id=OWNER))
        outbox.deletes.clear()

        press("adm:close", user_id=USER)

        assert not outbox.deletes, "a stranger deleted the owner's panel"
        assert uistate.last_inline("telegram", str(OWNER))


# --- retire fallbacks ----------------------------------------------------------


class TestRetireFallbacks:
    """Delete when possible, strip when not — and flag-off stays legacy."""

    @staticmethod
    def _connector(*, can_delete: bool) -> tuple[object, list]:
        calls: list[tuple[str, object]] = []

        class Connector:
            def delete_message(self, chat_id, message_id):
                if not can_delete:
                    raise NotImplementedError("no deleteMessage on this platform")
                calls.append(("delete", str(message_id)))
                return {"ok": True}

            def edit_message_reply_markup(self, chat_id, message_id, markup):
                calls.append(("strip", str(message_id)))
                return {"message_id": message_id}

        return Connector(), calls

    def test_retire_deletes_and_forgets_the_row(self, env, monkeypatch) -> None:
        connector, calls = self._connector(can_delete=True)
        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: connector)
        uistate.remember("telegram", "5", "42")

        retired = uistate.retire_message("telegram", "5", "42")

        assert retired == "42"
        assert calls == [("delete", "42")]
        assert uistate.last_inline("telegram", "5") == ""

    def test_retire_strips_when_the_platform_cannot_delete(self, env, monkeypatch) -> None:
        connector, calls = self._connector(can_delete=False)
        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: connector)
        uistate.remember("telegram", "5", "42")

        uistate.retire_message("telegram", "5", "42")

        assert calls == [("strip", "42")]
        assert uistate.last_inline("telegram", "5") == ""

    def test_flag_off_retire_only_strips(self, env, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "PANEL_LIFECYCLE", False)
        connector, calls = self._connector(can_delete=True)
        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: connector)

        retired = uistate.retire_message("telegram", "5", "42")

        assert retired == ""
        assert calls == [("strip", "42")]

    def test_close_strips_when_delete_is_impossible(self, env, monkeypatch) -> None:
        connector, calls = self._connector(can_delete=False)
        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: connector)

        closed = uistate.close_panel("telegram", "5", "42", user_id="9")

        assert closed == "42"
        assert calls == [("strip", "42")]


# --- rule C: the transient AI status ------------------------------------------


class StatusBox:
    """Connector recording the status line lifecycle (send → delete)."""

    def __init__(self) -> None:
        self.status_ids: list[int] = []
        self.deletes: list[str] = []
        self.rendered: list[str] = []
        self._next = 900

    def send_message_with_id(self, chat_id: str, text: str) -> int:
        self._next += 1
        self.status_ids.append(self._next)
        return self._next

    def delete_message(self, chat_id: str, message_id: int) -> dict:
        self.deletes.append(str(message_id))
        return {"ok": True}

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        self.rendered.append(str(text))
        return {"message_id": 500}

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        self.rendered.append(str(text))
        return {"message_id": message_id}


def _ask_handler() -> BaleCommandHandler:
    """A bare handler whose answer flows through the connector box."""
    return BaleCommandHandler.__new__(BaleCommandHandler)


def _run_ask(monkeypatch) -> StatusBox:
    """Run ``/ask`` with a stubbed provider and return the recording box."""
    box = StatusBox()
    monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: box)
    monkeypatch.setenv("AI_API_KEY", "k")
    with patch("services.ai.AIService.chat") as chat:
        chat.return_value = type("R", (), {"content": "پاسخ"})()
        _ask_handler().handle_command("1", "2", "/ask پایتون چیه؟")
    return box


class TestRuleC:
    """The status line must appear while the AI works and then disappear."""

    def test_the_status_is_sent_then_removed(self, env) -> None:
        box = _run_ask(env)

        assert box.status_ids, "no transient status was sent"
        assert str(box.status_ids[0]) in box.deletes, "the status outlived the answer"
        assert any("پاسخ" in text for text in box.rendered), "the answer never landed"

    def test_flag_off_sends_no_status_but_still_answers(self, env, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "PANEL_LIFECYCLE", False)

        box = StatusBox()
        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: box)
        monkeypatch.setenv("AI_API_KEY", "k")
        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "پاسخ"})()
            _ask_handler().handle_command("1", "2", "/ask سوال")

        assert box.status_ids == []
        assert any("پاسخ" in text for text in box.rendered)

    def test_a_connector_without_status_support_still_answers(self, env, monkeypatch) -> None:
        class Plain:
            """A connector without ``send_message_with_id``."""

            def send_message_with_markup(self, chat_id, text, markup):
                return {"message_id": 1}

            def delete_message(self, chat_id, message_id):
                return {"ok": True}

        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: Plain())
        monkeypatch.setenv("AI_API_KEY", "k")
        handler = _ask_handler()

        with patch("services.ai.AIService.chat") as chat:
            chat.return_value = type("R", (), {"content": "پاسخ"})()
            handler.handle_command("1", "2", "/ask سوال")

        assert handler.ai_status_start("1") == ""

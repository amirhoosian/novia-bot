"""MENU_V2 — the role-based persistent reply keyboard (RBAC view separation).

Boundaries under test:

* **rows** — a regular user gets exactly the five product keys and the admin
  panel is never mentioned; an admin's keyboard carries
  ``⚙️ پنل مدیریت ارشد`` as an extra row (dynamic RBAC through
  ``AdminService.is_admin``);
* **/start** — the welcome goes out with the ``MENU_V2`` intro text and the
  role keyboard attached;
* **routing** — every label of both keyboard generations navigates: the
  trigger reaches ``handle_admin``, wallet/plans/support/AI reach their own
  sections, and a legacy admin reply-key label is still recognised;
* **flag** — ``FEATURE_MENU_V2=false`` restores the legacy keyboard byte for
  byte.
"""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

from apps.bridge import keyboards as kb
from apps.bridge.commands import BaleCommandHandler
from apps.bridge.menu import handle_main_menu_text, is_reply_key_label

pytestmark = pytest.mark.django_db

ADMIN_ID = "777000"
USER_ID = "888000"
SUB_ADMIN_ID = "999000"

#: The exact five-key layout of the product spec.
USER_ROWS: list[list[str]] = [
    ["🛠️ ابزارهای هوش مصنوعی و فایل"],
    ["💳 کیف پول من", "📦 خرید اشتراک & پلن‌ها"],
    ["📩 پشتیبانی و تیکت", "👤 حساب کاربری"],
]


@pytest.fixture
def main_admin(monkeypatch):
    """Pin the main-admin id (the bare handler runs as the bale platform)."""
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN_ID)
    monkeypatch.setenv("BALE_ADMIN_USER_ID", ADMIN_ID)
    return ADMIN_ID


@pytest.fixture
def clean_support():
    """The support prompt store is process-wide — never leak a pending state."""
    from apps.support.commands import _PENDING

    _PENDING.clear()
    yield
    _PENDING.clear()


def bare_handler() -> BaleCommandHandler:
    """A handler whose screen/message output is inert (tests record it)."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    handler.send_message = Mock()  # type: ignore[method-assign]
    handler.send_screen = Mock()  # type: ignore[method-assign]
    return handler


class TestKeyboardRows:
    """The five spec keys plus the two admin-only rows."""

    def test_regular_user_gets_exactly_the_five_spec_keys(self, main_admin) -> None:
        assert kb.menu_keyboard_for(USER_ID, "telegram") == USER_ROWS

    def test_the_admin_row_never_leaks_to_regular_users(self, main_admin) -> None:
        flat = [label for row in kb.menu_keyboard_for(USER_ID, "telegram") for label in row]
        assert kb.ADMIN_TRIGGER_LABEL not in flat
        assert kb.ADMIN_PANEL_LABEL not in flat

    def test_the_owner_gets_the_panel_trigger_row_first(self, main_admin) -> None:
        rows = kb.menu_keyboard_for(ADMIN_ID, "telegram")
        assert rows[0] == [kb.ADMIN_TRIGGER_LABEL]
        assert rows[1] == [kb.ADMIN_PANEL_LABEL]
        assert rows[2:] == USER_ROWS

    def test_a_sub_admin_gets_only_the_operational_panel_trigger(self, main_admin) -> None:
        from apps.adminpanel.models import AdminUser

        AdminUser.objects.create(user_id=SUB_ADMIN_ID, platform="telegram")
        rows = kb.menu_keyboard_for(SUB_ADMIN_ID, "telegram")
        # Sub-admin gets operational panel trigger, NOT the superadmin trigger
        assert rows[0] == [kb.ADMIN_PANEL_LABEL]
        assert rows[1:] == USER_ROWS

    def test_menu_v2_off_restores_the_legacy_keyboard(self, main_admin, monkeypatch) -> None:
        monkeypatch.setitem(kb.FEATURE_FLAGS, "MENU_V2", False)
        assert kb.menu_keyboard_for(USER_ID, "telegram") == [list(r) for r in kb.MENU_KEYBOARD]
        assert kb.menu_intro() == kb.MENU_INTRO

    def test_menu_v2_on_uses_the_v2_intro(self, main_admin) -> None:
        assert kb.menu_intro() == kb.MENU_INTRO_V2
        assert "کیف پول" in kb.menu_intro()


class TestStartSendsTheKeyboard:
    """``/start`` attaches the role keyboard and the matching intro text."""

    @staticmethod
    def _record(monkeypatch) -> list[tuple[str, list]]:
        recorded: list[tuple[str, list]] = []

        class Recorder:
            def send_message_with_keyboard(self, chat_id, text, keyboard, placeholder=""):
                recorded.append((str(text), keyboard))
                return {"message_id": 1}

        monkeypatch.setattr("apps.platforms.registry.get_connector", lambda _p: Recorder())
        return recorded

    def test_start_attaches_the_user_keyboard_and_v2_intro(self, main_admin, monkeypatch) -> None:
        recorded = self._record(monkeypatch)
        bare_handler().handle_start("1", USER_ID)

        assert recorded, "/start did not attach the reply keyboard"
        text, keyboard = recorded[0]
        assert keyboard == USER_ROWS
        assert text == kb.MENU_INTRO_V2

    def test_start_for_an_admin_adds_the_trigger_row(self, main_admin, monkeypatch) -> None:
        recorded = self._record(monkeypatch)
        bare_handler().handle_start("1", ADMIN_ID)

        assert recorded
        _text, keyboard = recorded[0]
        assert keyboard[0] == [kb.ADMIN_TRIGGER_LABEL]


class TestLabelRouting:
    """Every hard-keyboard label opens its own section."""

    def test_the_trigger_label_opens_the_admin_command(self, main_admin) -> None:
        handler = bare_handler()
        with patch("apps.adminpanel.commands.handle_admin") as admin:
            handled = handle_main_menu_text(handler, "1", ADMIN_ID, kb.ADMIN_TRIGGER_LABEL)

        assert handled is True
        admin.assert_called_once_with(handler, "1", ADMIN_ID, "/admin")

    def test_wallet_and_plans_labels_open_their_dashboards(self, main_admin) -> None:
        handler = bare_handler()
        handler.handle_wallet = Mock()  # type: ignore[method-assign]
        handler.handle_plans = Mock()  # type: ignore[method-assign]

        assert handle_main_menu_text(handler, "1", USER_ID, "💳 کیف پول من") is True
        handler.handle_wallet.assert_called_once_with("1", USER_ID)

        assert handle_main_menu_text(handler, "1", USER_ID, "📦 خرید اشتراک & پلن‌ها") is True
        handler.handle_plans.assert_called_once_with("1", USER_ID)

    def test_the_ai_label_opens_the_category_picker(self, main_admin) -> None:
        handler = bare_handler()
        handled = handle_main_menu_text(handler, "1", USER_ID, "🛠️ ابزارهای هوش مصنوعی و فایل")

        assert handled is True
        handler.send_screen.assert_called_once()
        # The combined key opens the compact tier-1 picker, not a full menu.
        assert handler.send_screen.call_args[0][2] == kb.TOOLS

    def test_the_new_support_label_arms_the_ticket_prompt(self, main_admin, clean_support) -> None:
        from apps.support.commands import ASK_MESSAGE, PENDING_MESSAGE, get_pending

        handler = bare_handler()
        handled = handle_main_menu_text(handler, "1", USER_ID, "📩 پشتیبانی و تیکت")

        assert handled is True
        assert get_pending(handler.platform_name, USER_ID) == PENDING_MESSAGE
        handler.send_message.assert_called_once_with("1", ASK_MESSAGE)

    def test_the_account_label_shows_the_profile_card(self, main_admin) -> None:
        handler = bare_handler()
        handled = handle_main_menu_text(handler, "1", USER_ID, "👤 حساب کاربری")

        assert handled is True
        text = handler.send_screen.call_args[0][1]
        # The card is now the detailed profile (identity, role, dates, money).
        assert "👤 حساب کاربری" in text
        assert f"🆔 شناسه: {USER_ID}" in text
        assert "🎭 نقش" in text
        assert "💳 موجودی کیف پول" in text


class TestLabelRecognition:
    """Recognition drives the panel-retire branch in the text router."""

    def test_every_hard_keyboard_label_is_navigation(self, main_admin) -> None:
        for label in kb.menu_labels():
            assert is_reply_key_label(label), label

    def test_ordinary_messages_are_not_navigation(self, main_admin) -> None:
        assert is_reply_key_label("سلام دنیا") is False
        assert is_reply_key_label("") is False

    def test_legacy_admin_reply_labels_are_navigation_too(self, main_admin) -> None:
        from apps.adminpanel.keyboards import MENU_LABELS

        for label in MENU_LABELS.values():
            assert is_reply_key_label(label), label

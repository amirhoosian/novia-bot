"""SERVICE_TOGGLES — strict visibility policy (zero-clutter UX).

The rule under test is deliberately blunt: a service the owner switched off is
**absent** from the rendered markup. There must be no dead button that answers
"not available", so these tests assert on absence — never on a denial string.

Boundaries:

* **switches** — ``AI_ENABLED`` / ``FILE_TOOLS_ENABLED`` / ``PAYMENTS_ENABLED``
  default to ``on`` and persist through the owner panel;
* **reply keyboard** — hiding payments removes both the wallet and the plans
  rows; the combined tools row survives while *either* AI or files is on;
* **inline panels** — the matching inline buttons disappear and the rows they
  emptied are dropped (no ragged half-empty row);
* **owner** — the owner keeps every button (otherwise a hidden service could
  never be turned back on) and alone sees the global kill switch;
* **maintenance** — ``BOT_ENABLED`` off answers non-owners the single notice
  and still lets the owner through;
* **flag-off** — ``FEATURE_SERVICE_TOGGLES=false`` restores every button.
"""

from __future__ import annotations

import pytest

from apps.adminpanel import panel as admin_panel
from apps.bridge import keyboards as kb
from apps.core import bot_settings

pytestmark = pytest.mark.django_db

OWNER = "777000"
USER = "888000"

TOOLS = "🛠️ ابزارهای هوش مصنوعی و فایل"
WALLET = "💳 کیف پول من"
PLANS = "📦 خرید اشتراک & پلن‌ها"
SUPPORT = "📩 پشتیبانی و تیکت"
ACCOUNT = "👤 حساب کاربری"


@pytest.fixture
def owner(monkeypatch):
    """Pin the owner id used by the RBAC exemptions."""
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("BALE_ADMIN_USER_ID", OWNER)
    return OWNER


@pytest.fixture(autouse=True)
def restore_switches():
    """Never leak a switch state into the next test."""
    saved = dict(bot_settings.DEFAULTS)
    yield
    for key in bot_settings.SERVICE_KEYS:
        bot_settings.set_value(key, saved.get(key, "on"))


def flat(rows: list[list[str]]) -> list[str]:
    """Flatten reply-keyboard rows into labels."""
    return [label for row in rows for label in row]


def inline_labels(markup: dict) -> list[str]:
    """Flatten an inline markup into button labels."""
    return [b["text"] for row in markup["inline_keyboard"] for b in row]


class TestSwitchDefaults:
    """Every service is visible on a fresh install."""

    def test_all_services_default_to_on(self) -> None:
        for key in bot_settings.SERVICE_KEYS:
            assert bot_settings.service_on(key) is True, key

    def test_bot_enabled_is_the_inverse_of_maintenance(self) -> None:
        assert bot_settings.bot_enabled() is True
        bot_settings.set_maintenance(enabled=True)
        assert bot_settings.bot_enabled() is False
        bot_settings.set_maintenance(enabled=False)
        assert bot_settings.bot_enabled() is True

    def test_unknown_switch_fails_closed(self) -> None:
        assert bot_settings.service_on("NOPE_ENABLED") is False

    def test_set_service_rejects_an_unknown_key(self) -> None:
        with pytest.raises(KeyError):
            bot_settings.set_service("NOPE_ENABLED", enabled=True)


class TestReplyKeyboardHiding:
    """Disabled services vanish from the persistent keyboard."""

    def test_payments_off_hides_wallet_and_plans(self, owner) -> None:
        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        labels = flat(kb.menu_keyboard_for(USER, "telegram"))
        assert WALLET not in labels
        assert PLANS not in labels
        assert TOOLS in labels  # unrelated services stay
        assert SUPPORT in labels and ACCOUNT in labels

    def test_the_tools_row_survives_while_either_service_is_on(self, owner) -> None:
        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        assert TOOLS in flat(kb.menu_keyboard_for(USER, "telegram"))
        bot_settings.set_service(bot_settings.FILES_KEY, enabled=False)
        assert TOOLS not in flat(kb.menu_keyboard_for(USER, "telegram"))

    def test_a_row_that_lost_every_button_is_dropped(self, owner) -> None:
        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        rows = kb.menu_keyboard_for(USER, "telegram")
        assert all(row for row in rows)  # no empty row is rendered
        assert WALLET not in flat(rows)

    def test_no_dead_button_is_left_behind(self, owner) -> None:
        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        rows = kb.menu_keyboard_for(USER, "telegram")
        # Every surviving row still carries a label we can actually route.
        from apps.bridge.menu import is_reply_key_label

        assert all(is_reply_key_label(label) for label in flat(rows))


class TestInlineHiding:
    """The same rule applies to the inline panels."""

    def test_payments_off_hides_the_inline_buttons(self, owner) -> None:
        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        labels = inline_labels(kb.main_menu_ikb(user_id=USER, platform="telegram"))
        assert "👛 کیف پول" not in labels
        assert "⭐ اشتراک" not in labels
        assert "🤖 هوش مصنوعی" in labels

    def test_emptied_rows_are_dropped_not_left_empty(self, owner) -> None:
        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        rows = kb.main_menu_ikb(user_id=USER, platform="telegram")["inline_keyboard"]
        assert all(row for row in rows)

    def test_unconditional_buttons_always_survive(self, owner) -> None:
        for key in bot_settings.SERVICE_KEYS:
            bot_settings.set_service(key, enabled=False)
        labels = inline_labels(kb.main_menu_ikb(user_id=USER, platform="telegram"))
        assert "❓ راهنما" in labels
        assert "ℹ️ درباره" in labels
        assert "❌ بستن" in labels


class TestOwnerExemption:
    """The owner must never be blinded — they own the switches."""

    def test_owner_keeps_hidden_buttons(self, owner) -> None:
        for key in bot_settings.SERVICE_KEYS:
            bot_settings.set_service(key, enabled=False)
        labels = flat(kb.menu_keyboard_for(OWNER, "telegram"))
        assert TOOLS in labels and WALLET in labels and PLANS in labels

    def test_service_visible_honours_the_owner(self, owner) -> None:
        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        assert bot_settings.service_visible("AI_ENABLED", user_id=OWNER, platform="telegram")
        assert not bot_settings.service_visible("AI_ENABLED", user_id=USER, platform="telegram")


class TestFlagOff:
    """The flag-off branch keeps every button visible."""

    def test_flag_off_restores_every_row(self, owner, monkeypatch) -> None:
        from config.feature_flags import FEATURE_FLAGS

        bot_settings.set_service(bot_settings.PAYMENTS_KEY, enabled=False)
        monkeypatch.setitem(FEATURE_FLAGS, "SERVICE_TOGGLES", False)
        labels = flat(kb.menu_keyboard_for(USER, "telegram"))
        assert WALLET in labels and PLANS in labels

    def test_flag_off_restores_every_inline_button(self, owner, monkeypatch) -> None:
        from config.feature_flags import FEATURE_FLAGS

        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        monkeypatch.setitem(FEATURE_FLAGS, "SERVICE_TOGGLES", False)
        labels = inline_labels(kb.main_menu_ikb(user_id=USER, platform="telegram"))
        assert "🤖 هوش مصنوعی" in labels


class TestMaintenanceGate:
    """``BOT_ENABLED`` off parks non-owners behind a single notice."""

    def test_the_spec_notice_is_the_default(self) -> None:
        assert bot_settings.maintenance_message() == (
            "⚠️ ربات در حال حاضر جهت به‌روزرسانی سیستم موقتاً از دسترس خارج است."
        )

    def test_owner_is_never_gated_out(self, owner) -> None:
        from apps.bridge.views import TelegramWebhookAPIView

        bot_settings.set_maintenance(enabled=True)
        view = TelegramWebhookAPIView.__new__(TelegramWebhookAPIView)
        view.source_platform = "telegram"
        data = {"message": {"from": {"id": OWNER}, "chat": {"id": OWNER}, "text": "/start"}}
        assert view._gate_update(data) == ""


class TestPanelSwitches:
    """The global kill switch is owner-only (strictly hidden from sub-admins)."""

    def test_owner_sees_the_switches(self, owner) -> None:
        rows = kb_labels(kb.panel_rows(OWNER, "telegram"))
        assert any(r.startswith("🔴 خاموش‌کردن کل ربات") for r in rows)
        assert any("فعال/غیرفعال هوش مصنوعی" in r for r in rows)

    def test_a_regular_user_sees_none_of_them(self, owner) -> None:
        rows = kb_labels(kb.panel_rows(USER, "telegram"))
        assert "🔴 خاموش‌کردن کل ربات" not in rows
        assert not [r for r in rows if "فعال/غیرفعال" in r]

    def test_the_switch_label_shows_the_live_state(self, owner) -> None:
        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        rows = kb_labels(kb.panel_rows(OWNER, "telegram"))
        ai_row = [r for r in rows if "هوش مصنوعی" in r and "فعال/غیرفعال" in r][0]
        assert "❌" in ai_row

    def test_toggling_flips_the_stored_switch(self, owner) -> None:
        from apps.adminpanel.panel import _service_toggle

        assert bot_settings.service_on(bot_settings.AI_KEY) is True
        screen = _service_toggle(bot_settings.AI_KEY, platform="telegram", user_id=OWNER)
        assert bot_settings.service_on(bot_settings.AI_KEY) is False
        assert screen.buttons  # refreshed home is rendered
        _service_toggle(bot_settings.AI_KEY, platform="telegram", user_id=OWNER)
        assert bot_settings.service_on(bot_settings.AI_KEY) is True

    def test_bot_toggle_flips_maintenance(self, owner) -> None:
        from apps.adminpanel.panel import _bot_toggle

        _bot_toggle(platform="telegram", user_id=OWNER)
        assert bot_settings.bot_enabled() is False
        _bot_toggle(platform="telegram", user_id=OWNER)
        assert bot_settings.bot_enabled() is True

    def test_an_unknown_service_key_is_refused(self, owner) -> None:
        from apps.adminpanel.panel import _service_toggle

        screen = _service_toggle("NOPE", platform="telegram", user_id=OWNER)
        assert screen.alert


def kb_labels(rows: list[list[tuple[str, str]]]) -> list[str]:
    """Flatten panel button rows into labels."""
    return [label for row in rows for label, _ in row]


#: The panel's rendered home (owner-conditional) for the RBAC tests above.
kb.panel_rows = lambda user_id="", platform="": admin_panel.panel_menu_buttons(
    user_id=user_id, platform=platform
)

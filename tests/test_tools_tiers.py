"""The two-tier tools flow (AI vs. files) — zero-clutter selection panels.

The combined reply key ``🛠️ ابزارهای هوش مصنوعی و فایل`` used to dump the user
straight into the AI menu, burying every other control. It now opens a compact
tier-1 with exactly two categories, and each category reveals its own tier-2.

Boundaries under test:

* **tier-1** — exactly the two category buttons plus the close row, and nothing
  else;
* **tier-2** — each submenu carries its own tools and a way back to tier-1;
* **visibility** — a category whose service is switched off is hidden entirely
  (no dead button), and the owner keeps it so it can be re-enabled;
* **non-regression** — the full AI menu, the full file menu and the upload
  fast-path picker are untouched by this change;
* **routing** — the tier buttons resolve to real screens.
"""

from __future__ import annotations

import pytest

from apps.bridge import keyboards as kb
from apps.bridge.menu import SCREEN_LABELS

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
USER = "4242"


def labels(markup: dict) -> list[str]:
    """Flatten a markup into its button labels, row by row."""
    return [b["text"] for row in markup["inline_keyboard"] for b in row]


def data(markup: dict) -> list[str]:
    """Flatten a markup into its ``callback_data`` values."""
    return [b["callback_data"] for row in markup["inline_keyboard"] for b in row]


@pytest.fixture(autouse=True)
def restore_switches():
    """Never leak a switch state into the next test."""
    from apps.core import bot_settings

    saved = dict(bot_settings.DEFAULTS)
    yield
    for key in bot_settings.SERVICE_KEYS:
        bot_settings.set_value(key, saved.get(key, "on"))


class TestTier1:
    """The compact category picker."""

    def test_it_has_only_the_two_categories_and_close(self) -> None:
        rows = labels(kb.tools_ikb())
        assert rows == [
            "🤖 ابزارها و دستیار هوش مصنوعی",
            "📁 ابزارها و پردازش فایل",
            "❌ بستن",
        ]

    def test_each_category_points_at_its_tier2_screen(self) -> None:
        assert data(kb.tools_ikb()) == [
            f"nav:{kb.AI_TOOLS}",
            f"nav:{kb.FILE_TOOLS}",
            kb.CLOSE_DATA,
        ]

    def test_the_close_row_is_the_universal_one(self) -> None:
        assert kb.CLOSE_DATA in data(kb.tools_ikb())


class TestTier2Ai:
    """The AI submenu."""

    def test_it_lists_chat_vision_and_back(self) -> None:
        rows = labels(kb.ai_tools_ikb())
        assert rows == [
            "💬 چت و گفتگو با هوش مصنوعی",
            "📷 استخراج متن / دیداری (Vision)",
            "🔙 بازگشت به انتخاب ابزارها",
        ]

    def test_the_back_row_returns_to_tier1(self) -> None:
        assert data(kb.ai_tools_ikb())[-1] == f"nav:{kb.TOOLS}"

    def test_the_actions_run_real_commands(self) -> None:
        assert data(kb.ai_tools_ikb())[0] == "act:ai:ask"
        assert data(kb.ai_tools_ikb())[1] == "act:f:ocr"


class TestTier2Files:
    """The file category offers three groups, each with its own tools."""

    def test_it_lists_the_three_file_categories(self) -> None:
        rows = labels(kb.file_category_ikb())
        assert rows == [
            "📄 ابزارهای اختصاصی PDF",
            "🔄 تبدیل فرمت اسناد و اسلاید",
            "🛠️ ابزارهای پروژه‌ای و کاربردی",
            "🔙 بازگشت به انتخاب ابزارها",
        ]

    def test_each_category_opens_its_own_screen(self) -> None:
        assert data(kb.file_category_ikb()) == [
            f"nav:{kb.FILE_PDF}",
            f"nav:{kb.FILE_CONVERT}",
            f"nav:{kb.FILE_PROJECT}",
            f"nav:{kb.TOOLS}",
        ]

    def test_the_pdf_group_pairs_lock_and_unlock(self) -> None:
        rows = kb.file_pdf_ikb()["inline_keyboard"]
        assert any(
            {b["text"] for b in row} == {"🔐 رمزگذاری", "🔓 بازکردن رمز PDF"}
            for row in rows
            if len(row) == 2
        ), "lock/unlock must sit side by side"

    def test_the_project_group_pairs_repair_and_corrupt(self) -> None:
        rows = kb.file_project_ikb()["inline_keyboard"]
        assert any(
            {b["text"] for b in row}
            == {"🛠️ ترمیم فایل آسیب‌دیده", "💥 خراب‌کننده فایل (تمدید ددلاین)"}
            for row in rows
            if len(row) == 2
        )

    def test_every_action_is_a_real_file_tool(self) -> None:
        from apps.files.models import FileAction

        rows: list = []
        for builder in (kb.file_pdf_ikb, kb.file_convert_ikb, kb.file_project_ikb):
            rows.extend(builder()["inline_keyboard"])
        actions = [
            b["callback_data"].removeprefix("act:f:")
            for row in rows
            for b in row
            if str(b.get("callback_data", "")).startswith("act:")
        ]
        assert actions, "the file groups must offer real tools"
        for action in actions:
            assert action in FileAction.values, action

    def test_every_group_can_go_back_to_the_categories(self) -> None:
        for builder in (kb.file_pdf_ikb, kb.file_convert_ikb, kb.file_project_ikb):
            assert data(builder())[-2] == f"nav:{kb.FILE_TOOLS}"


class TestVisibility:
    """A disabled category is hidden, never shown-and-refused."""

    def test_ai_off_hides_the_ai_category(self) -> None:
        from apps.core import bot_settings

        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        rows = labels(kb.tools_ikb(user_id=str(USER), platform="telegram"))
        assert "🤖 ابزارها و دستیار هوش مصنوعی" not in rows
        assert "📁 ابزارها و پردازش فایل" in rows

    def test_files_off_hides_the_file_category(self) -> None:
        from apps.core import bot_settings

        bot_settings.set_service(bot_settings.FILES_KEY, enabled=False)
        rows = labels(kb.tools_ikb(user_id=str(USER), platform="telegram"))
        assert "📁 ابزارها و پردازش فایل" not in rows
        assert "🤖 ابزارها و دستیار هوش مصنوعی" in rows

    def test_both_off_leaves_only_the_close_row(self) -> None:
        from apps.core import bot_settings

        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        bot_settings.set_service(bot_settings.FILES_KEY, enabled=False)
        assert labels(kb.tools_ikb(user_id=str(USER), platform="telegram")) == ["❌ بستن"]

    def test_the_owner_keeps_a_hidden_category(self, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
        from apps.core import bot_settings

        bot_settings.set_service(bot_settings.AI_KEY, enabled=False)
        rows = labels(kb.tools_ikb(user_id=OWNER, platform="telegram"))
        assert "🤖 ابزارها و دستیار هوش مصنوعی" in rows


class TestNoRegression:
    """The existing menus are untouched by the tier split."""

    def test_the_full_ai_menu_is_unchanged(self) -> None:
        rows = labels(kb.ai_ikb())
        assert "💬 پرسش از هوش مصنوعی" in rows
        assert "📝 خلاصه‌سازی" in rows

    def test_the_full_file_menu_is_unchanged(self) -> None:
        rows = labels(kb.files_ikb())
        assert "🧩 ادغام" in rows
        assert len(rows) > 20, "the full file menu must keep every tool"

    def test_the_upload_fast_path_picker_still_takes_a_ref(self) -> None:
        rows = labels(kb.file_tools_ikb("abc"))
        assert "📄 استخراج متن" in rows

    def test_the_combined_key_routes_to_tier1(self) -> None:
        assert SCREEN_LABELS["🛠️ ابزارهای هوش مصنوعی و فایل"] == kb.TOOLS

    def test_the_tier_screens_are_registered(self) -> None:
        for screen in (kb.TOOLS, kb.AI_TOOLS, kb.FILE_TOOLS):
            assert kb.keyboard_for(screen) is not None

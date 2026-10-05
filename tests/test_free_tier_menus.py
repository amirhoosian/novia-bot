"""``FREE_TIER`` — no AI button may be rendered in any menu.

The rule: while ``FREE_TIER`` is on, every AI entry point (chat, summary,
translate, vision/OCR) disappears from **every** rendered menu, owner
included — the ``/ask``-style commands themselves stay reachable, only the
buttons go. Switching the flag back off must restore the menus byte-for-byte.
"""

from __future__ import annotations

import pytest

from apps.bridge import keyboards as kb
from config.feature_flags import FEATURE_FLAGS

pytestmark = pytest.mark.django_db

#: The three ``callback_data`` shapes an AI button can carry.
AI_PREFIXES = ("act:ai:", "nav:ai", "act:f:ocr")

#: Every keyboard that can carry an AI entry point, by screen/function name.
AI_BEARING: dict[str, object] = {
    "ai_ikb": kb.ai_ikb,
    "ai_answer_ikb": kb.ai_answer_ikb,
    "ai_tools_ikb": lambda: kb.ai_tools_ikb(user_id="42", platform="bale"),
    "tools_ikb": lambda: kb.tools_ikb(user_id="42", platform="bale"),
    "main_menu_ikb": lambda: kb.main_menu_ikb(user_id="42", platform="bale"),
    "files_ikb": kb.files_ikb,
    "file_convert_ikb": kb.file_convert_ikb,
}


def _data(markup: dict) -> list[str]:
    """Every ``callback_data`` of a rendered markup, row by row.

    Args:
        markup: An ``InlineKeyboardMarkup`` dict.

    Returns:
        The callback payloads in render order.
    """
    return [
        str(button.get("callback_data") or "")
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


def _ai_buttons(data: list[str]) -> list[str]:
    """The AI entry points among ``data``.

    Args:
        data: Callback payloads of a rendered keyboard.

    Returns:
        Every payload that starts an AI flow.
    """
    return [item for item in data if item.startswith(AI_PREFIXES)]


class TestFreeTierOn:
    """``FREE_TIER=true``: AI buttons leave every menu."""

    @pytest.mark.parametrize("name", sorted(AI_BEARING))
    def test_no_ai_button_is_rendered_anywhere(self, name: str, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        leaked = _ai_buttons(_data(AI_BEARING[name]()))  # type: ignore[operator]
        assert leaked == [], f"{name} still offers AI buttons: {leaked}"

    @pytest.mark.parametrize("name", sorted(AI_BEARING))
    def test_the_rest_of_the_menu_survives(self, name: str, monkeypatch) -> None:
        """Hiding AI must never blank a screen or drop its file/nav buttons."""
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        data = _data(AI_BEARING[name]())  # type: ignore[operator]
        assert data, f"{name} rendered an empty keyboard"

    def test_the_ai_category_row_is_gone_from_the_tools_picker(self, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        data = _data(kb.tools_ikb(user_id="42", platform="bale"))
        assert "nav:ai_tools" not in data, "the AI category row must not render"
        assert "nav:file_tools" in data, "the file category must stay"
        assert "user:close" in data

    def test_the_file_screens_keep_every_non_ai_tool(self, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        data = _data(kb.files_ikb())
        assert "act:f:merge" in data
        assert "act:f:convert" in data, "conversion is not an AI tool"
        assert "act:f:ocr" not in data, "OCR goes with the AI buttons"
        assert "nav:home" in data

        converting = _data(kb.file_convert_ikb())
        assert "act:f:convert" in converting
        assert "act:f:ocr" not in converting

    def test_the_ai_screen_keeps_its_navigation(self, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        data = _data(kb.ai_ikb())
        assert "nav:status" in data
        assert "nav:home" in data
        assert "user:close" in data

    def test_free_tier_beats_the_service_toggles_being_off(self, monkeypatch) -> None:
        """``FREE_TIER`` must not depend on ``SERVICE_TOGGLES`` to hide AI."""
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        monkeypatch.setitem(FEATURE_FLAGS, "SERVICE_TOGGLES", False)
        assert _ai_buttons(_data(kb.ai_tools_ikb(user_id="42", platform="bale"))) == []
        assert _ai_buttons(_data(kb.main_menu_ikb(user_id="42", platform="bale"))) == []

    def test_the_combined_reply_row_is_never_owned_by_ai(self, monkeypatch) -> None:
        """The hard-keyboard tools row becomes a pure file-tools entry."""
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        assert kb._service_of(kb.TOOLS_LABEL) != kb.AI_KEY

    def test_the_helper_reports_the_flag(self, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        assert kb.ai_buttons_hidden() is True


class TestFreeTierOff:
    """The default posture: every AI button renders exactly as before."""

    @pytest.mark.parametrize("name", sorted(AI_BEARING))
    def test_each_menu_still_carries_its_ai_entry_points(self, name: str) -> None:
        assert FEATURE_FLAGS["FREE_TIER"] is False, "the flag must default to off"
        assert _ai_buttons(_data(AI_BEARING[name]())), f"{name} lost its AI buttons"

    def test_drop_ai_buttons_is_a_noop_when_the_flag_is_off(self) -> None:
        rows = [[("💬 چت", "act:ai:ask"), ("🏠 خانه", "nav:home")]]
        assert kb.drop_ai_buttons(rows) == rows

    def test_drop_ai_buttons_removes_whole_rows_that_emptied(self, monkeypatch) -> None:
        monkeypatch.setitem(FEATURE_FLAGS, "FREE_TIER", True)
        rows = [[("💬 چت", "act:ai:ask")], [("🏠 خانه", "nav:home")]]
        assert kb.drop_ai_buttons(rows) == [[("🏠 خانه", "nav:home")]]

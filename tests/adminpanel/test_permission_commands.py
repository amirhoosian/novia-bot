"""Crafted bot commands and callbacks cannot cross owner-only boundaries."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apps.adminpanel.auth import AdminAuth
from apps.adminpanel.services import AdminService

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
ADMIN = "771201"
PLATFORM = "telegram"


@pytest.fixture
def admin(monkeypatch):
    """Create an ordinary admin with default operational permissions."""
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    return AdminAuth.resolve(user_id=ADMIN, platform=PLATFORM)


def _handler():
    """Create the minimal command handler used by admin commands."""
    handler = SimpleNamespace(platform_name=PLATFORM)
    handler.sent = []
    handler.send_message = lambda chat_id, text: handler.sent.append(text)
    return handler


def test_maintenance_and_sales_commands_are_owner_only(admin) -> None:
    from apps.adminpanel.commands import handle_admin_maintenance, handle_admin_sales

    handler = _handler()
    handle_admin_maintenance(handler, "chat", ADMIN, "/admin_maintenance on")
    handle_admin_sales(handler, "chat", ADMIN, "/admin_sales off")

    assert len(handler.sent) == 2
    assert all("مدیر اصلی" in text for text in handler.sent)


def test_owner_only_command_usage_is_not_exposed_to_admin(admin) -> None:
    from apps.adminpanel.commands import (
        handle_admin_add,
        handle_admin_broadcast,
        handle_admin_delete_user,
        handle_admin_discount,
        handle_admin_maintenance,
        handle_admin_perm_toggle,
        handle_admin_perms,
        handle_admin_plan_create,
        handle_admin_plan_delete,
        handle_admin_plan_edit,
        handle_admin_remove,
        handle_admin_sales,
    )

    handler = _handler()
    protected_commands = (
        (handle_admin_add, "/admin_add"),
        (handle_admin_remove, "/admin_remove"),
        (handle_admin_perms, "/admin_perms"),
        (handle_admin_perm_toggle, "/admin_perm_toggle"),
        (handle_admin_maintenance, "/admin_maintenance"),
        (handle_admin_sales, "/admin_sales"),
        (handle_admin_broadcast, "/admin_broadcast"),
        (handle_admin_plan_create, "/admin_plan_create"),
        (handle_admin_plan_edit, "/admin_plan_edit"),
        (handle_admin_plan_delete, "/admin_plan_delete"),
        (handle_admin_discount, "/admin_discount"),
        (handle_admin_delete_user, "/admin_delete_user"),
    )
    for command, text in protected_commands:
        command(handler, "chat", ADMIN, text)

    assert len(handler.sent) == len(protected_commands)
    assert all("مدیر اصلی" in text for text in handler.sent)


def test_global_broadcast_command_is_owner_only(admin) -> None:
    from apps.adminpanel.commands import handle_admin_broadcast

    handler = _handler()
    with patch("apps.adminpanel.broadcast.broadcast") as broadcast:
        handle_admin_broadcast(handler, "chat", ADMIN, "/admin_broadcast all")

    broadcast.assert_not_called()
    assert "مدیر اصلی" in handler.sent[-1]


def test_payment_card_configuration_is_owner_only(admin) -> None:
    from apps.payments.commands import handle_admin_setcard

    handler = _handler()
    with patch("apps.payments.card.set_card") as set_card:
        handle_admin_setcard(handler, "chat", ADMIN, "/admin_setcard 1234567890123456 name")

    set_card.assert_not_called()
    assert "فقط برای مدیر اصلی" in handler.sent[-1]


def test_crafted_admin_management_callback_is_refused(admin) -> None:
    from apps.adminpanel import admin_panel

    prompt_cache = MagicMock()
    prompt_cache.get.return_value = None
    prompt_cache.has_key.return_value = False
    with (
        patch.object(admin_panel, "_PROMPT_CACHE", prompt_cache),
        patch.object(admin_panel, "_answer") as answer,
        patch.object(admin_panel, "_show") as show,
    ):
        admin_panel.handle_callback(
            platform=PLATFORM,
            callback_data="apan:admins",
            callback_query_id="cb",
            user_id=ADMIN,
            chat_id="chat",
        )

    answer.assert_called_once()
    assert answer.call_args.kwargs["alert"] is True
    show.assert_not_called()


def test_admin_panel_statistics_do_not_query_tool_history(admin) -> None:
    from apps.adminpanel import admin_panel

    snapshot = SimpleNamespace(
        total_users=0,
        active_24h=0,
        new_week=0,
        premium=0,
        banned=0,
        balance_total=0,
        tx_total=0,
        payments_approved=0,
        revenue=0,
        files_total=0,
    )
    with (
        patch.object(admin_panel.AdminService, "stats", return_value=snapshot),
        patch.object(
            admin_panel.AdminService, "top_tools", return_value=[("private-tool", 9)]
        ) as top_tools,
    ):
        screen = admin_panel._stats_screen(admin)

    top_tools.assert_not_called()
    assert "private-tool" not in screen["text"]

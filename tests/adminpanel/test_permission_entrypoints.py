"""Direct WebApp requests must honor admin permissions server-side."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from apps.adminpanel.models import AdminRole, AdminUser
from apps.adminpanel.permissions import Permission
from apps.adminpanel.services import AdminService
from tests.test_webapp_and_userinfo import make_init_data

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
ADMIN = "771101"
PLATFORM = "telegram"
TOKEN = "123456:TEST-TOKEN"
STATS = "/api/v1/webapp/admin/stats/"
ADMINS = "/api/v1/webapp/admin/admins/"
SETTINGS = "/api/v1/admin/settings/"


@pytest.fixture
def env(monkeypatch):
    """Pin owner identity and signed WebApp credentials."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)


def get(client, url: str, user_id: str):
    """Send a signed GET request."""
    return client.get(url, HTTP_X_INIT_DATA=make_init_data(int(user_id), token=TOKEN))


def post(client, url: str, body: dict, user_id: str):
    """Send a signed JSON POST request."""
    return client.post(
        url,
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(user_id), token=TOKEN),
    )


def test_admin_cannot_read_owner_statistics_or_tool_history(client, env) -> None:
    AdminUser.objects.create(
        user_id=ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["statistics.view"],
    )
    with (
        patch("apps.adminpanel.domain.AdminService.stats") as stats,
        patch(
            "apps.adminpanel.domain.AdminService.top_tools",
            return_value=[("private-tool", 37)],
        ) as top_tools,
    ):
        response = get(client, STATS, ADMIN)

    assert response.status_code == 403
    stats.assert_not_called()
    top_tools.assert_not_called()
    assert "private-tool" not in response.content.decode()


def test_owner_can_read_top_tool_history(client, env) -> None:
    with patch(
        "apps.adminpanel.domain.AdminService.top_tools",
        return_value=[("owner-tool", 4)],
    ) as top_tools:
        response = get(client, STATS, OWNER)

    assert response.status_code == 200
    assert response.json()["top_tools"] == [{"action": "owner-tool", "count": 4}]
    top_tools.assert_called_once()


def test_admin_cannot_manage_admins_or_change_owner_role_directly(client, env) -> None:
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)
    AdminService.add_sub_admin(user_id="771103", added_by=OWNER, permissions="", platform=PLATFORM)

    assert get(client, ADMINS, ADMIN).status_code == 403
    add = post(client, ADMINS, {"user_id": "771102"}, ADMIN)
    promote = post(
        client,
        "/api/v1/webapp/admin/role/",
        {"user_id": ADMIN, "role": "owner"},
        ADMIN,
    )
    self_permissions = post(
        client,
        f"{ADMINS}{ADMIN}/",
        {"action": "permissions", "permissions": ["admins.manage"]},
        ADMIN,
    )
    other_permissions = post(
        client,
        f"{ADMINS}771103/",
        {"action": "permissions", "permissions": ["users.view"]},
        ADMIN,
    )

    assert add.status_code == promote.status_code == 403
    assert self_permissions.status_code == other_permissions.status_code == 403
    assert not AdminUser.objects.filter(user_id="771102", platform=PLATFORM).exists()
    assert not AdminUser.objects.get(user_id=ADMIN, platform=PLATFORM).role == AdminRole.MAIN


def test_admin_cannot_read_or_change_global_settings_directly(client, env) -> None:
    AdminService.add_sub_admin(user_id=ADMIN, added_by=OWNER, permissions="", platform=PLATFORM)

    assert get(client, SETTINGS, ADMIN).status_code == 403
    response = post(
        client,
        "/api/v1/admin/settings/update/",
        {"key": "PAYMENTS_ENABLED", "value": "off"},
        ADMIN,
    )
    assert response.status_code == 403


def test_crafted_owner_only_permission_does_not_grant_global_sales(client, env) -> None:
    AdminUser.objects.create(
        user_id=ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=[Permission.SALES_MANAGE],
    )

    response = post(
        client,
        "/api/v1/webapp/admin/sales/",
        {"open": False},
        ADMIN,
    )

    assert response.status_code == 403

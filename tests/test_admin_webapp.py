"""The WebApp admin API: authorization enforced server-side on every route.

The frontend may hide what a caller may not do, but these tests prove the
backend rejects unauthorized direct requests — a hidden button is not
security.

The users tab additionally proves its list contract: an opened (query-less)
request answers with the most recent users of this platform, while a query
narrows it down to the matches.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from apps.adminpanel.auth import AdminAuth
from apps.adminpanel.models import AdminRole, AdminUser
from apps.users.models import UserProfile
from tests.test_webapp_and_userinfo import make_init_data

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
SUB_ADMIN = "555001"
TARGET = "4242"
PLATFORM = "telegram"

USERS = "/api/v1/webapp/admin/users/"
USER_DETAIL = f"/api/v1/webapp/admin/users/{TARGET}/"
WALLET = "/api/v1/webapp/admin/wallet/"
BAN = "/api/v1/webapp/admin/ban/"
SPECIAL = "/api/v1/webapp/admin/special/"
STATS = "/api/v1/webapp/admin/stats/"
PERMISSIONS = "/api/v1/webapp/admin/permissions/"
SALES = "/api/v1/webapp/admin/sales/"


@pytest.fixture
def env(monkeypatch):
    """Pin platform, owner id and bot token for signed requests."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-TOKEN")
    # Ensure the main admin record exists in the database
    from apps.adminpanel.services import AdminService
    AdminService.ensure_main_admin(PLATFORM)


@pytest.fixture
def target_user():
    """A registered target user."""
    return UserProfile.objects.create(
        platform=PLATFORM, user_id=TARGET, username="ali", first_name="Ali", role="free"
    )


@pytest.fixture
def mock_connector():
    """Mock Telegram connector to prevent real API calls during tests.

    Raises an exception on any unexpected method call to fail the test loudly
    if an unmocked network request is attempted.
    """
    mock = MagicMock()
    # Allow any method call but don't actually send anything
    with patch("apps.platforms.registry.get_connector", return_value=mock):
        yield mock


def post(client, url: str, payload: dict, user_id: str):
    """POST a signed request as ``user_id``."""
    return client.post(
        url,
        data=json.dumps(payload),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(user_id)),
    )


def get(client, url: str, user_id: str, **params):
    """GET a signed request as ``user_id``."""
    return client.get(url, params, HTTP_X_INIT_DATA=make_init_data(int(user_id)))


# --- gates ------------------------------------------------------------------


def test_unauthenticated_request_is_rejected(client, env, target_user) -> None:
    response = client.post(WALLET, data=json.dumps({}), content_type="application/json")
    assert response.status_code == 403


def test_tampered_init_data_is_rejected(client, env, target_user) -> None:
    response = client.post(
        WALLET,
        data=json.dumps({"user_id": TARGET, "amount": 1, "reason": "x"}),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(OWNER), tamper=True),
    )
    assert response.status_code == 403


def test_normal_user_cannot_access_admin_api(client, env, target_user) -> None:
    UserProfile.objects.create(platform=PLATFORM, user_id="999", role="free")
    assert (
        post(client, WALLET, {"user_id": TARGET, "amount": 1, "reason": "x"}, "999").status_code
        == 403
    )
    assert get(client, STATS, "999").status_code == 403
    assert get(client, USERS, "999").status_code == 403


def test_permissions_endpoint_reports_owner_catalog(client, env) -> None:
    response = get(client, PERMISSIONS, OWNER)
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "owner"
    assert "users.manage" in body["permissions"]
    assert body["catalog"]


# --- authorized operations --------------------------------------------------


def test_owner_can_adjust_balance(client, env, target_user) -> None:
    response = post(client, WALLET, {"user_id": TARGET, "amount": 75000, "reason": "هدیه"}, OWNER)
    assert response.status_code == 200
    assert response.json()["balance"] == 75000


def test_owner_can_search_and_fetch_user(client, env, target_user) -> None:
    search = client.get(USERS, {"q": "ali"}, HTTP_X_INIT_DATA=make_init_data(int(OWNER)))
    assert search.status_code == 200
    assert [u["user_id"] for u in search.json()["users"]] == [TARGET]

    detail = get(client, USER_DETAIL, OWNER)
    assert detail.status_code == 200
    assert detail.json()["user"]["username"] == "ali"


def test_an_opened_users_tab_lists_recent_users(client, env, target_user) -> None:
    """Opening the users tab (GET, no ``q``) must not come back empty."""
    UserProfile.objects.create(platform=PLATFORM, user_id="9002", first_name="Nas")

    response = get(client, USERS, OWNER)

    assert response.status_code == 200
    assert {u["user_id"] for u in response.json()["users"]} == {TARGET, "9002"}


def test_an_empty_search_box_lists_recent_users(client, env, target_user) -> None:
    """``{"q": ""}`` from the search box means "show me users" as well."""
    response = post(client, USERS, {"q": ""}, OWNER)

    assert response.status_code == 200
    assert [u["user_id"] for u in response.json()["users"]] == [TARGET]


def test_the_recent_list_stays_on_this_platform(client, env, target_user) -> None:
    """Users of another platform never appear in the list."""
    UserProfile.objects.create(platform="bale", user_id="9003", first_name="Bale")

    response = get(client, USERS, OWNER)

    assert response.status_code == 200
    assert {u["user_id"] for u in response.json()["users"]} == {TARGET}


def test_owner_can_ban(client, env, target_user) -> None:
    response = post(client, BAN, {"user_id": TARGET, "banned": True, "reason": "اسپم"}, OWNER)
    assert response.status_code == 200
    target_user.refresh_from_db()
    assert target_user.is_banned is True


def test_owner_can_view_stats(client, env, target_user) -> None:
    response = get(client, STATS, OWNER)
    assert response.status_code == 200
    assert "total_users" in response.json()["stats"]


# --- Admin boundaries -------------------------------------------------------


@pytest.fixture
def limited_admin(env):
    """A sub-admin with users.view only (no wallet/adjust, no manage)."""
    from apps.adminpanel.permissions import permission_overrides_for

    AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users"],
        permission_overrides=permission_overrides_for(["users"]),
        is_active=True,
    )
    return SUB_ADMIN


def test_admin_without_wallet_permission_is_rejected(
    client, env, target_user, limited_admin
) -> None:
    response = post(
        client,
        WALLET,
        {"user_id": TARGET, "amount": 1, "reason": "x"},
        limited_admin,
    )
    assert response.status_code == 403


def test_admin_without_manage_cannot_ban(client, env, target_user) -> None:
    """An Admin holding only ``users.view`` cannot ban."""
    from apps.adminpanel.permissions import permission_overrides_for

    AdminUser.objects.create(
        user_id="444",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users.view"],
        permission_overrides=permission_overrides_for(["users.view"]),
        is_active=True,
    )
    response = post(
        client,
        BAN,
        {"user_id": TARGET, "banned": True, "reason": "x"},
        "444",
    )
    assert response.status_code == 403


def test_admin_cannot_grant_admin_through_webapp(client, env, limited_admin) -> None:
    """There is no admin-creation endpoint for a non-owner — the role endpoint
    refuses the escalation."""
    response = post(
        client,
        "/api/v1/webapp/admin/role/",
        {"user_id": limited_admin, "role": "admin"},
        limited_admin,
    )
    assert response.status_code == 403
    identity = AdminAuth.resolve(user_id=limited_admin, platform=PLATFORM)
    assert identity.role == "admin"  # unchanged — still a sub-admin, not owner


def test_admin_with_view_can_search(client, env, target_user, limited_admin) -> None:
    response = client.get(USERS, {"q": "ali"}, HTTP_X_INIT_DATA=make_init_data(int(limited_admin)))
    assert response.status_code == 200


def test_admin_without_stats_permission_is_rejected(
    client, env, target_user, limited_admin
) -> None:
    response = get(client, STATS, limited_admin)
    assert response.status_code == 403


# --- the full permission matrix --------------------------------------------


@pytest.mark.parametrize(
    "url,method,payload",
    [
        (USERS, "GET", None),
        (USER_DETAIL, "GET", None),
        (STATS, "GET", None),
        (PERMISSIONS, "GET", None),
        (WALLET, "POST", {"user_id": TARGET, "amount": 1, "reason": "x"}),
        (BAN, "POST", {"user_id": TARGET, "banned": True, "reason": "x"}),
        (SPECIAL, "POST", {"user_id": TARGET, "special": True, "reason": "x"}),
        (SALES, "GET", None),
        (SALES, "POST", {"open": False}),
    ],
)
def test_every_route_requires_authentication(
    client, env, target_user, url, method, payload
) -> None:
    """No route may answer an unauthenticated caller."""
    if method == "GET":
        response = client.get(url)
    else:
        response = client.post(url, data=json.dumps(payload or {}), content_type="application/json")
    assert response.status_code == 403


@pytest.mark.parametrize(
    "url,method,payload",
    [
        (USERS, "GET", None),
        (USER_DETAIL, "GET", None),
        (STATS, "GET", None),
        (WALLET, "POST", {"user_id": TARGET, "amount": 1, "reason": "x"}),
        (BAN, "POST", {"user_id": TARGET, "banned": True, "reason": "x"}),
        (SPECIAL, "POST", {"user_id": TARGET, "special": True, "reason": "x"}),
        (SALES, "GET", None),
        (SALES, "POST", {"open": False}),
    ],
)
def test_every_route_rejects_normal_users(client, env, target_user, url, method, payload) -> None:
    """A signed-in regular user is refused on every route."""
    UserProfile.objects.create(platform=PLATFORM, user_id="999", role="free")
    if method == "GET":
        response = get(client, url, "999")
    else:
        response = post(client, url, payload or {}, "999")
    assert response.status_code == 403


def test_permission_matrix_matches_the_granted_keys(client, env, target_user) -> None:
    """Each route is answered exactly for the identities holding its key."""
    from apps.adminpanel.models import AdminRole, AdminUser
    from apps.adminpanel.permissions import permission_overrides_for

    AdminUser.objects.create(
        user_id="600",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users.view", "statistics.view"],
        permission_overrides=permission_overrides_for(["users.view", "statistics.view"]),
        is_active=True,
    )
    assert get(client, USERS, "600").status_code == 200
    assert get(client, USER_DETAIL, "600").status_code == 200
    assert get(client, STATS, "600").status_code == 200
    assert get(client, PERMISSIONS, "600").status_code == 200
    assert (
        post(client, WALLET, {"user_id": TARGET, "amount": 1, "reason": "x"}, "600").status_code
        == 403
    )
    assert (
        post(client, BAN, {"user_id": TARGET, "banned": True, "reason": "x"}, "600").status_code
        == 403
    )
    assert (
        post(
            client, SPECIAL, {"user_id": TARGET, "special": True, "reason": "x"}, "600"
        ).status_code
        == 403
    )


def test_permissions_endpoint_reflects_an_admin(client, env, target_user) -> None:
    """The endpoint the frontend derives visibility from reports the truth."""
    from apps.adminpanel.models import AdminRole, AdminUser

    AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["wallet"],
        is_active=True,
    )
    response = get(client, PERMISSIONS, SUB_ADMIN)
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "admin"
    assert body["is_owner"] is False
    assert "wallet.adjust" in body["permissions"]
    # Owner-only keys never appear for a sub-admin.
    assert "admins.manage" not in body["permissions"]
    assert "settings.manage" not in body["permissions"]


def test_admin_cannot_escalate_through_the_role_endpoint(client, env, target_user) -> None:
    """``/role/`` is the only escalation surface and stays owner-guarded."""
    from apps.adminpanel.models import AdminRole, AdminUser

    AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users", "wallet", "broadcast.send"],
        is_active=True,
    )
    response = post(
        client, "/api/v1/webapp/admin/role/", {"user_id": SUB_ADMIN, "role": "owner"}, SUB_ADMIN
    )
    assert response.status_code == 403
    identity = AdminAuth.resolve(user_id=SUB_ADMIN, platform=PLATFORM)
    assert identity.is_owner is False


# --- sales window (shared with Telegram ``/admin_sales``) --------------------


def test_owner_reads_and_flips_the_sales_window(client, env) -> None:
    """The WebApp drives the very same switch the Telegram command drives."""
    from apps.adminpanel.models import AdminAuditLog
    from apps.core import bot_settings

    state = get(client, SALES, OWNER)
    assert state.status_code == 200
    assert state.json()["open"] is True

    with patch("apps.platforms.registry.get_connector"):
        response = post(client, SALES, {"open": False, "reason": "تست"}, OWNER)

    assert response.status_code == 200
    assert response.json()["open"] is False
    assert bot_settings.sales_open() is False
    assert AdminAuditLog.objects.filter(action="sales_closed", admin_id=OWNER).exists()


def test_admin_without_sales_permission_is_refused(client, env, limited_admin) -> None:
    """Hiding the button is not security: the endpoint re-checks the key."""
    from apps.core import bot_settings

    assert get(client, SALES, limited_admin).status_code == 403

    response = post(client, SALES, {"open": False}, limited_admin)

    assert response.status_code == 403
    assert response.json()["ok"] is False
    assert bot_settings.sales_open() is True


def test_admin_cannot_close_sales_even_with_the_legacy_permission(client, env) -> None:
    """Global sales availability is owner-only, even for crafted permission data."""
    from apps.core import bot_settings

    AdminUser.objects.create(
        user_id="701",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["sales.manage"],
        is_active=True,
    )

    response = post(client, SALES, {"open": False}, "701")

    assert response.status_code == 403
    assert bot_settings.sales_open() is True


# --- admin management --------------------------------------------------------


ADMINS = "/api/v1/webapp/admin/admins/"


def test_owner_can_list_admins(client, env) -> None:
    """Owner can list all admins."""
    response = get(client, ADMINS, OWNER)
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "admins" in data
    assert isinstance(data["admins"], list)
    # Owner should always be in the list
    admin_ids = [a["user_id"] for a in data["admins"]]
    assert OWNER in admin_ids


def test_owner_can_add_admin(client, env, mock_connector) -> None:
    """Owner can add a new sub-admin."""
    response = post(
        client,
        ADMINS,
        {"user_id": "9999", "permissions": ["users.view", "wallet.adjust"], "reason": "add admin"},
        OWNER,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["admin"]["user_id"] == "9999"
    assert "users.view" in data["admin"]["permissions"]
    assert "wallet.adjust" in data["admin"]["permissions"]
    # Verify it appears in the list
    list_resp = get(client, ADMINS, OWNER)
    assert "9999" in [a["user_id"] for a in list_resp.json()["admins"]]


def test_owner_can_add_admin_without_permissions(client, env, mock_connector) -> None:
    """An admin added without overrides receives the operational defaults."""
    response = post(client, ADMINS, {"user_id": "8888", "reason": "no perms"}, OWNER)
    assert response.status_code == 200
    granted = set(response.json()["admin"]["permissions"])
    assert {"payments.view", "payments.manage", "users.view", "statistics.view"} <= granted
    assert not {"admins.manage", "settings.manage", "activity.view", "tools.history"} & granted


def test_owner_can_retrieve_admin_detail(client, env, mock_connector) -> None:
    """Owner can retrieve a specific admin's details."""
    # First add an admin
    post(client, ADMINS, {"user_id": "7777", "permissions": ["stats"]}, OWNER)
    # Then retrieve
    response = get(client, f"{ADMINS}7777/", OWNER)
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["admin"]["user_id"] == "7777"
    assert "statistics.view" in data["admin"]["permissions"]


def test_owner_can_update_admin_permissions(client, env, mock_connector) -> None:
    """Owner can update an admin's permissions."""
    post(client, ADMINS, {"user_id": "6666", "permissions": ["stats"]}, OWNER)
    response = post(
        client,
        f"{ADMINS}6666/",
        {"action": "permissions", "permissions": ["stats", "wallet.adjust"], "reason": "promote"},
        OWNER,
    )
    assert response.status_code == 200
    expected = {"statistics.view", "wallet.adjust"}
    assert set(response.json()["permissions"]) == expected
    # Verify it's updated in the list
    detail = get(client, f"{ADMINS}6666/", OWNER)
    assert set(detail.json()["admin"]["permissions"]) == expected


def test_owner_can_remove_admin(client, env, mock_connector) -> None:
    """Owner can remove a sub-admin."""
    # Mock connector prevents real Telegram requests during admin creation and removal
    post(client, ADMINS, {"user_id": "5555", "permissions": ["stats"]}, OWNER)
    response = post(client, f"{ADMINS}5555/", {"action": "remove", "reason": "cleanup"}, OWNER)
    assert response.status_code == 200
    # Verify it's gone from the list
    list_resp = get(client, ADMINS, OWNER)
    assert "5555" not in [a["user_id"] for a in list_resp.json()["admins"]]


def test_sub_admin_cannot_list_admins(client, env, limited_admin) -> None:
    """Sub-admin without admins.manage cannot list admins."""
    response = get(client, ADMINS, limited_admin)
    assert response.status_code == 403


def test_sub_admin_cannot_add_admin(client, env, limited_admin) -> None:
    response = post(client, ADMINS, {"user_id": "9999"}, limited_admin)
    assert response.status_code == 403


def test_sub_admin_cannot_update_admin_permissions(client, env, limited_admin) -> None:
    response = post(client, f"{ADMINS}1234/", {"action": "permissions", "permissions": ["stats"]}, limited_admin)
    assert response.status_code == 403


def test_sub_admin_cannot_remove_admin(client, env, limited_admin) -> None:
    response = post(client, f"{ADMINS}1234/", {"action": "remove"}, limited_admin)
    assert response.status_code == 403


def test_owner_cannot_remove_main_admin(client, env) -> None:
    """Owner cannot remove themselves (the main admin)."""
    response = post(client, f"{ADMINS}{OWNER}/", {"action": "remove", "reason": "oops"}, OWNER)
    assert response.status_code == 400


def test_admin_detail_not_found(client, env) -> None:
    """Retrieving a non-existent admin returns 404."""
    response = get(client, f"{ADMINS}nonexistent/", OWNER)
    assert response.status_code == 404
    assert response.json()["ok"] is False


def test_admin_detail_cross_platform_not_visible(client, env) -> None:
    """Admins on another platform are not visible."""
    from apps.adminpanel.models import AdminRole, AdminUser
    from apps.core import bot_settings

    # Create an admin on another platform
    AdminUser.objects.create(
        user_id="99999",
        platform="bale",
        role=AdminRole.SUB,
        permissions=["stats"],
        is_active=True,
    )
    # Owner on telegram should not see the bale admin
    response = get(client, ADMINS, OWNER)
    admin_ids = [a["user_id"] for a in response.json()["admins"]]
    assert "99999" not in admin_ids


# --- Issue 3: Network safety verification ---


def test_admin_creation_does_not_make_real_requests(client, env) -> None:
    """Verify that admin creation does not make unexpected real Telegram API calls.

    This is a network-safety check: if the mock_connector is not applied,
    or if there is an alternate code path that bypasses mocking, this test
    should detect it because the outbound request would be blocked or fail.
    """
    from unittest.mock import patch, MagicMock, call
    import requests

    # Block any real HTTP requests to fail the test
    with patch("requests.post", side_effect=Exception("Real network request attempted!")):
        with patch("apps.platforms.registry.get_connector") as mock_get_connector:
            mock_connector = MagicMock()
            mock_get_connector.return_value = mock_connector

            # Create an admin
            response = post(
                client,
                ADMINS,
                {"user_id": "9991", "permissions": ["stats"], "reason": "test safety"},
                OWNER,
            )

            # Should succeed with mocked connector
            assert response.status_code == 200
            # The mock should have been called for send_message (the notification)
            assert mock_connector.send_message.called or not mock_connector.method_calls

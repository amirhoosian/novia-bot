"""The WebApp admin API: authorization enforced server-side on every route.

The frontend may hide what a caller may not do, but these tests prove the
backend rejects unauthorized direct requests — a hidden button is not
security.
"""

from __future__ import annotations

import json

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


@pytest.fixture
def env(monkeypatch):
    """Pin platform, owner id and bot token for signed requests."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-TOKEN")


@pytest.fixture
def target_user():
    """A registered target user."""
    return UserProfile.objects.create(
        platform=PLATFORM, user_id=TARGET, username="ali", first_name="Ali", role="free"
    )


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
    AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users"],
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
    AdminUser.objects.create(
        user_id="444",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users.view"],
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

    AdminUser.objects.create(
        user_id="600",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users.view", "statistics.view"],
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

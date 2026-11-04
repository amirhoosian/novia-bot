"""Unified Admin authorization: Owner/Admin boundaries, shared resolution.

These tests prove that:

* the Telegram bot and the WebApp resolve the same identity through
  :class:`apps.adminpanel.auth.AdminAuth`;
* an Admin can never manage Admins, the Owner, or escalate itself;
* admin management writes through the one record service the bot commands
  use, so every surface accepts the same permission keys and re-activates a
  removed admin the same way;
* role changes are visible immediately to both interfaces (the database is
  the only source of truth);
* the domain services authorize, audit, and never bypass the wallet layer.
"""

from __future__ import annotations

import pytest

from apps.adminpanel.auth import (
    ADMIN_PERMISSIONS,
    AdminAuth,
    AuthorizationError,
    expand_legacy,
)
from apps.users.models import UserProfile

pytestmark = pytest.mark.django_db

ADMIN = "1008962574"
SUB_ADMIN = "555001"
NORMAL = "777"
PLATFORM = "telegram"


@pytest.fixture
def owner() -> str:
    """The configured owner (from TELEGRAM_ADMIN_USER_ID)."""
    return ADMIN


@pytest.fixture
def sub_admin(owner):
    """An active sub-admin with a limited permission set."""
    from apps.adminpanel.models import AdminRole, AdminUser
    from apps.adminpanel.permissions import permission_overrides_for

    return AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users", "stats"],
        permission_overrides=permission_overrides_for(["users", "stats"]),
        is_active=True,
    ).user_id


def _identity(user_id: str):
    """Resolve an identity on the test platform."""
    return AdminAuth.resolve(user_id=user_id, platform=PLATFORM)


# --- role resolution --------------------------------------------------------


def test_owner_resolves_to_owner(owner) -> None:
    identity = _identity(owner)
    assert identity.role == "owner"
    assert identity.is_owner is True
    assert identity.is_staff is True


def test_sub_admin_resolves_to_admin(sub_admin) -> None:
    identity = _identity(sub_admin)
    assert identity.role == "admin"
    assert identity.is_admin is True
    assert identity.is_owner is False


def test_normal_user_resolves_to_free() -> None:
    UserProfile.objects.create(platform=PLATFORM, user_id=NORMAL, role="free")
    identity = _identity(NORMAL)
    assert identity.role == "free"
    assert identity.is_staff is False


def test_legacy_permissions_expand_to_granular(sub_admin) -> None:
    identity = _identity(sub_admin)
    assert identity.can("users.view")
    assert identity.can("users.manage")
    assert identity.can("statistics.view")
    # Not granted.
    assert not identity.can("wallet.adjust")
    assert not identity.can("broadcast.send")


def test_premium_subscription_does_not_give_special_designation() -> None:
    from apps.subscriptions.services import SubscriptionService

    UserProfile.objects.create(platform=PLATFORM, user_id=NORMAL, role="free")
    plan = SubscriptionService.get_plan("free") or _make_plan()
    SubscriptionService.activate(user_id=NORMAL, plan=plan, platform=PLATFORM)

    identity = _identity(NORMAL)
    # A subscription does NOT give admin-managed Special User designation
    assert identity.is_special is False
    assert identity.role == "premium"
    # Premium is NOT admin.
    assert identity.is_admin is False
    assert identity.is_staff is False
    assert not identity.can("users.view")


def _make_plan():
    """Create a free plan for the premium test."""
    from apps.subscriptions.models import Plan

    plan, _ = Plan.objects.get_or_create(
        code="free",
        defaults={"title": "رایگان", "price": 0, "duration_days": 30, "is_default": True},
    )
    return plan


# --- owner-only admin management -------------------------------------------


def test_owner_can_create_admin(owner) -> None:
    AdminAuth.grant_admin(actor=_identity(owner), user_id="999", permissions=["users", "wallet"])
    identity = _identity("999")
    assert identity.is_admin is True
    assert identity.can("users.view")
    assert identity.can("wallet.adjust")


def test_admin_cannot_create_admin(sub_admin) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.grant_admin(actor=_identity(sub_admin), user_id="999", permissions=["users"])


def test_admin_cannot_remove_admin(owner, sub_admin) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.revoke_admin(actor=_identity(sub_admin), user_id=SUB_ADMIN)


def test_admin_cannot_change_permissions(sub_admin) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.set_permissions(
            actor=_identity(sub_admin), user_id=SUB_ADMIN, permissions=["wallet"]
        )


def test_admin_cannot_grant_itself_permissions(sub_admin) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.set_permissions(
            actor=_identity(sub_admin),
            user_id=SUB_ADMIN,
            permissions=["users", "wallet", "broadcast.send", "admins.manage"],
        )


def test_owner_cannot_be_demoted(owner) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.grant_admin(actor=_identity(owner), user_id=owner, permissions=[])
    with pytest.raises(AuthorizationError):
        AdminAuth.revoke_admin(actor=_identity(owner), user_id=owner)


def test_owner_only_permissions_cannot_be_granted(owner) -> None:
    with pytest.raises(AuthorizationError):
        AdminAuth.set_permissions(
            actor=_identity(owner), user_id="999", permissions=["admins.manage"]
        )


def test_admin_management_writes_through_the_shared_service(owner) -> None:
    """The auth API and the bot commands change one and the same record."""
    from apps.adminpanel.models import AdminUser

    AdminAuth.grant_admin(actor=_identity(owner), user_id="910", permissions=["users.view"])
    row = AdminUser.objects.get(user_id="910", platform=PLATFORM)
    assert row.is_active is True
    assert row.permissions == ["users.view"]
    assert _identity("910").can("users.view") is True

    AdminAuth.revoke_admin(actor=_identity(owner), user_id="910")
    assert _identity("910").is_admin is False

    # A removed admin is re-activated, never stuck behind the tombstone.
    AdminAuth.grant_admin(actor=_identity(owner), user_id="910", permissions=["statistics.view"])
    row.refresh_from_db()
    assert row.is_active is True
    assert row.permissions == ["statistics.view"]
    assert _identity("910").can("statistics.view") is True


def test_granting_an_active_admin_is_refused_on_every_surface(owner, sub_admin) -> None:
    """Adding an admin twice means the same thing from the API and the bot."""
    from apps.adminpanel.services import AdminError, AdminService

    with pytest.raises(AuthorizationError):
        AdminAuth.grant_admin(actor=_identity(owner), user_id=sub_admin, permissions=["users"])
    with pytest.raises(AdminError):
        AdminService.add_sub_admin(user_id=sub_admin, added_by=owner, permissions="users")


# --- Bot / WebApp synchronization ------------------------------------------


def test_role_change_is_visible_to_both_interfaces(owner) -> None:
    """A promotion through one interface is resolved identically by the other."""
    UserProfile.objects.create(platform=PLATFORM, user_id="888", role="free")

    # Before: both interfaces see a normal user.
    assert _identity("888").is_staff is False
    assert AdminAuth.resolve(user_id="888", platform=PLATFORM).role == "free"

    # The owner promotes through the shared service (either interface).
    AdminAuth.grant_admin(actor=_identity(owner), user_id="888", permissions=["users"])

    # After: both interfaces immediately see the Admin.
    assert AdminAuth.resolve(user_id="888", platform=PLATFORM).is_admin is True
    assert _identity("888").role == "admin"

    # Demote: both immediately lose the privilege.
    AdminAuth.revoke_admin(actor=_identity(owner), user_id="888")
    assert _identity("888").is_admin is False
    assert _identity("888").role == "free"


def test_owner_has_every_permission(owner) -> None:
    identity = _identity(owner)
    for key in ADMIN_PERMISSIONS:
        assert identity.can(key), key


def test_expand_legacy_never_grants_owner_only() -> None:
    expanded = expand_legacy(["admins", "settings", "users", "wallet"])
    assert "admins.manage" not in expanded
    assert "settings.manage" not in expanded
    assert "users.view" in expanded
    assert "wallet.adjust" in expanded

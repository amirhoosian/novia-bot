"""Default admin permissions and durable owner overrides."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.adminpanel.auth import AdminAuth
from apps.adminpanel.models import AdminRole, AdminUser
from apps.adminpanel.permissions import (
    ADMIN_ONLY,
    OWNER_ONLY,
    Permission,
    apply_default_permissions,
)
from apps.adminpanel.services import AdminService

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
PLATFORM = "telegram"


def owner(monkeypatch):
    """Resolve the configured owner in the isolated test platform."""
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    return AdminAuth.resolve(user_id=OWNER, platform=PLATFORM)


def test_new_admin_gets_operational_defaults(monkeypatch) -> None:
    owner(monkeypatch)
    row = AdminService.add_sub_admin(
        user_id="771001", added_by=OWNER, permissions="", platform=PLATFORM
    )
    identity = AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM)

    assert ADMIN_ONLY <= identity.permissions
    assert identity.can(Permission.PAYMENTS_MANAGE)
    assert not identity.can(Permission.ADMINS_MANAGE)
    assert not identity.can(Permission.SETTINGS_MANAGE)
    assert not identity.can(Permission.ACTIVITY_VIEW)


def test_existing_admin_without_owner_decision_uses_defaults(monkeypatch) -> None:
    owner(monkeypatch)
    row = AdminUser.objects.create(
        user_id="771002", platform=PLATFORM, role=AdminRole.SUB, permissions=[]
    )

    identity = AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM)

    assert identity.permissions == ADMIN_ONLY
    row.refresh_from_db()
    assert row.permissions == []
    assert row.permission_overrides is None


def test_legacy_partial_row_gets_defaults_without_an_audit_decision(monkeypatch) -> None:
    owner(monkeypatch)
    row = AdminUser.objects.create(
        user_id="771003", platform=PLATFORM, role=AdminRole.SUB, permissions=["stats"]
    )

    identity = AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM)

    assert identity.permissions == ADMIN_ONLY
    assert identity.can(Permission.STATISTICS_VIEW)
    assert identity.can(Permission.PAYMENTS_MANAGE)


def test_owner_can_disable_and_reenable_a_permission(monkeypatch) -> None:
    actor = owner(monkeypatch)
    row = AdminService.add_sub_admin(
        user_id="771004", added_by=OWNER, permissions="", platform=PLATFORM
    )
    selection = sorted(ADMIN_ONLY - {Permission.PAYMENTS_MANAGE})

    with patch("apps.adminpanel.restrictions.notify_owner_text", return_value=True):
        from apps.adminpanel.domain import AdminService as DomainService

        DomainService.set_admin_permissions(
            actor=actor, user_id=row.user_id, permissions=selection, reason="test"
        )

    row.refresh_from_db()
    assert row.permission_overrides[Permission.PAYMENTS_MANAGE] is False
    assert not AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM).can(
        Permission.PAYMENTS_MANAGE
    )

    with patch("apps.adminpanel.restrictions.notify_owner_text", return_value=True):
        DomainService.set_admin_permissions(
            actor=actor,
            user_id=row.user_id,
            permissions=sorted(ADMIN_ONLY),
            reason="re-enable",
        )
    assert AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM).can(Permission.PAYMENTS_MANAGE)


def test_unrelated_updates_and_initialization_preserve_disabled_permission(monkeypatch) -> None:
    actor = owner(monkeypatch)
    row = AdminService.add_sub_admin(
        user_id="771005", added_by=OWNER, permissions="", platform=PLATFORM
    )
    AdminService.set_permissions(
        user_id=row.user_id,
        permissions=sorted(ADMIN_ONLY - {Permission.PAYMENTS_MANAGE}),
        platform=PLATFORM,
    )
    row.refresh_from_db()
    row.added_by = "another-owner-profile-edit"
    row.save(update_fields=["added_by"])

    apply_default_permissions(row)
    resolved_after_restart = AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM)

    assert not resolved_after_restart.can(Permission.PAYMENTS_MANAGE)
    assert row.permission_overrides[Permission.PAYMENTS_MANAGE] is False
    assert actor.is_owner


def test_reactivation_preserves_existing_owner_overrides(monkeypatch) -> None:
    owner(monkeypatch)
    row = AdminService.add_sub_admin(
        user_id="771006", added_by=OWNER, permissions="", platform=PLATFORM
    )
    AdminService.set_permissions(
        user_id=row.user_id,
        permissions=sorted(ADMIN_ONLY - {Permission.USERS_MANAGE}),
        platform=PLATFORM,
    )
    AdminService.remove_admin(user_id=row.user_id, platform=PLATFORM)

    restored = AdminService.add_sub_admin(
        user_id=row.user_id, added_by=OWNER, permissions="", platform=PLATFORM
    )

    assert not AdminAuth.resolve(user_id=restored.user_id, platform=PLATFORM).can(
        Permission.USERS_MANAGE
    )


def test_owner_only_keys_cannot_be_granted_by_row_data(monkeypatch) -> None:
    actor = owner(monkeypatch)
    row = AdminUser.objects.create(
        user_id="771007",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=sorted(OWNER_ONLY),
        permission_overrides=dict.fromkeys(OWNER_ONLY, True),
    )

    identity = AdminAuth.resolve(user_id=row.user_id, platform=PLATFORM)

    assert not identity.is_owner
    assert not any(identity.can(key) for key in OWNER_ONLY)
    assert all(actor.can(key) for key in OWNER_ONLY)


def test_owner_identity_is_configured_not_a_database_role(monkeypatch) -> None:
    identity = owner(monkeypatch)
    AdminUser.objects.update_or_create(
        user_id=OWNER,
        platform=PLATFORM,
        defaults={"role": AdminRole.SUB, "permissions": [], "is_active": True},
    )

    resolved = AdminAuth.resolve(user_id=OWNER, platform=PLATFORM)

    assert resolved.is_owner
    assert all(resolved.can(key) for key in OWNER_ONLY | ADMIN_ONLY)
    assert identity.is_owner

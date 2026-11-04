"""Historical owner permission decisions survive the override migration."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)


def test_migration_preserves_owner_decisions_and_reverses_cleanly() -> None:
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    old_target = [("adminpanel", "0002_adminauditlog")]
    try:
        executor.migrate(old_target)
        old_apps = MigrationExecutor(connection).loader.project_state(old_target).apps
        AdminUser = old_apps.get_model("adminpanel", "AdminUser")
        AdminAuditLog = old_apps.get_model("adminpanel", "AdminAuditLog")

        selected = AdminUser.objects.create(
            user_id="91001",
            platform="telegram",
            role="sub",
            permissions=["payments.manage"],
        )
        no_history = AdminUser.objects.create(user_id="91002", platform="telegram", role="sub")
        empty_add = AdminUser.objects.create(user_id="91003", platform="telegram", role="sub")
        empty_update = AdminUser.objects.create(user_id="91004", platform="telegram", role="sub")
        added_selection = AdminUser.objects.create(user_id="91005", platform="telegram", role="sub")
        AdminAuditLog.objects.create(
            admin_id="1008962574",
            platform="telegram",
            action="admin_perms",
            target_id=selected.user_id,
            reason="selected payment review",
            detail={"permissions": ["payments"]},
        )
        AdminAuditLog.objects.create(
            admin_id="1008962574",
            platform="telegram",
            action="admin_added",
            target_id=empty_add.user_id,
            reason="no explicit selection",
            detail={"permissions": []},
        )
        AdminAuditLog.objects.create(
            admin_id="1008962574",
            platform="telegram",
            action="admin_perms",
            target_id=empty_update.user_id,
            reason="disable all",
            detail={"permissions": []},
        )
        AdminAuditLog.objects.create(
            admin_id="1008962574",
            platform="telegram",
            action="admin_added",
            target_id=added_selection.user_id,
            reason="selected users",
            detail={"permissions": ["users"]},
        )

        MigrationExecutor(connection).migrate(latest)
        new_apps = MigrationExecutor(connection).loader.project_state(latest).apps
        UpdatedAdmin = new_apps.get_model("adminpanel", "AdminUser")

        selected_overrides = UpdatedAdmin.objects.get(pk=selected.pk).permission_overrides
        assert selected_overrides["payments.view"] is True
        assert selected_overrides["payments.manage"] is True
        assert selected_overrides["users.manage"] is False
        assert "statistics.view" not in selected_overrides
        assert UpdatedAdmin.objects.get(pk=no_history.pk).permission_overrides is None
        assert UpdatedAdmin.objects.get(pk=empty_add.pk).permission_overrides is None
        assert UpdatedAdmin.objects.get(pk=added_selection.pk).permission_overrides["users.manage"]
        assert set(UpdatedAdmin.objects.get(pk=empty_update.pk).permission_overrides.values()) == {
            False
        }

        updated_selected = UpdatedAdmin.objects.get(pk=selected.pk)
        assert updated_selected.permissions == ["payments.manage"]

        MigrationExecutor(connection).migrate(old_target)
        reversed_apps = MigrationExecutor(connection).loader.project_state(old_target).apps
        ReversedAdmin = reversed_apps.get_model("adminpanel", "AdminUser")
        reversed_selected = ReversedAdmin.objects.get(pk=selected.pk)
        assert "permission_overrides" not in {
            field.name for field in ReversedAdmin._meta.get_fields()
        }
        assert reversed_selected.permissions == ["payments.manage"]
        assert (
            reversed_apps.get_model("adminpanel", "AdminAuditLog")
            .objects.filter(target_id=selected.user_id, action="admin_perms")
            .exists()
        )

        MigrationExecutor(connection).migrate(latest)
        roundtrip_apps = MigrationExecutor(connection).loader.project_state(latest).apps
        RoundtripAdmin = roundtrip_apps.get_model("adminpanel", "AdminUser")
        assert RoundtripAdmin.objects.get(pk=selected.pk).permission_overrides == selected_overrides
        assert set(
            RoundtripAdmin.objects.get(pk=empty_update.pk).permission_overrides.values()
        ) == {False}
    finally:
        MigrationExecutor(connection).migrate(latest)

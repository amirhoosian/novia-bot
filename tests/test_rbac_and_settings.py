"""Hard RBAC boundaries, restriction audits/alerts and the global toggles."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.adminpanel import rbac, restrictions
from apps.adminpanel.models import AdminAuditLog, CriticalAction, PendingApproval
from apps.adminpanel.services import AdminService
from apps.bridge.commands import BaleCommandHandler
from apps.core.permissions import ALL_PERMISSIONS
from apps.users.models import UserProfile, UserRole

pytestmark = pytest.mark.django_db

MAIN = "259162804"
SUB = "111111"
TARGET = "555001"


@pytest.fixture(autouse=True)
def platform(monkeypatch):
    """Bale is the active platform and ``MAIN`` owns the bot."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "bale")
    monkeypatch.setenv("BALE_ADMIN_USER_ID", MAIN)


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Build a handler whose replies land in a list instead of the network."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    return handler, sent


def add_sub(permissions: str) -> None:
    """Create an active sub-admin holding ``permissions``."""
    if AdminService.get(SUB, "bale") is None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions=permissions)


class TestHardBoundaries:
    """The owner-only actions are refused for every other admin."""

    @pytest.mark.parametrize(
        "action", ["manage_admins", "pricing", "delete_user", "global_settings"]
    )
    def test_owner_passes_every_boundary(self, action: str) -> None:
        rbac.assert_can(MAIN, action, platform="bale")

    @pytest.mark.parametrize(
        "action", ["manage_admins", "pricing", "delete_user", "global_settings"]
    )
    def test_sub_admin_is_refused_every_boundary(self, action: str) -> None:
        # A sub-admin holding *every* permission still cannot cross the line.
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="x")
        AdminService.set_permissions(user_id=SUB, permissions=list(ALL_PERMISSIONS))
        assert rbac.can(SUB, action, platform="bale") is False
        with pytest.raises(rbac.RbacError):
            rbac.assert_can(SUB, action, platform="bale")

    def test_unknown_action_fails_closed(self) -> None:
        assert rbac.can(MAIN, "does_not_exist", platform="bale") is False

    def test_sub_admin_cannot_grant_admin_or_owner_roles(self) -> None:
        add_sub("stats")
        assert rbac.may_grant_role(SUB, "admin", platform="bale") is False
        assert rbac.may_grant_role(SUB, "owner", platform="bale") is False

    def test_owner_may_grant_every_role(self) -> None:
        for role in ("admin", "owner", "premium", "free"):
            assert rbac.may_grant_role(MAIN, role, platform="bale") is True

    def test_plain_user_may_not_grant_any_role(self) -> None:
        assert rbac.may_grant_role("4242", "premium", platform="bale") is False


class TestRestrictionCommands:
    """Ban / restrict / fine: mandatory reason, audit row, owner alert."""

    def test_ban_without_reason_is_refused(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_ban {TARGET}")
        assert UserProfile.objects.filter(user_id=TARGET, is_banned=True).exists() is False
        assert "دلیل" in sent[-1]

    def test_ban_with_reason_marks_the_profile_and_audits(self) -> None:
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", MAIN, f"/admin_ban {TARGET} تقلب در پرداخت")
        profile = UserProfile.objects.get(user_id=TARGET)
        assert profile.is_banned is True
        assert profile.ban_reason == "تقلب در پرداخت"
        row = AdminAuditLog.objects.get(action="ban")
        assert row.target_id == TARGET
        assert row.reason == "تقلب در پرداخت"
        assert "مسدودسازی" in sent[-1]

    def test_ban_alerts_the_owner_with_the_exact_line(self) -> None:
        handler, _sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, f"/admin_ban {TARGET} تقلب")
        expected = (
            f"Alert: Admin {MAIN} applied restriction مسدودسازی " f"on User {TARGET}. Reason: تقلب"
        )
        conn.return_value.send_message.assert_called_with(MAIN, expected)

    def test_sub_admin_with_users_permission_may_ban(self) -> None:
        add_sub("users")
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", SUB, f"/admin_ban {TARGET} سوءاستفاده")
        assert UserProfile.objects.filter(user_id=TARGET, is_banned=True).exists() is True
        assert AdminAuditLog.objects.filter(admin_id=SUB).count() == 1

    def test_sub_admin_without_users_permission_is_denied(self) -> None:
        add_sub("stats")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, f"/admin_ban {TARGET} دلیلی")
        assert UserProfile.objects.filter(user_id=TARGET, is_banned=True).exists() is False
        assert "دسترسی" in sent[-1]

    def test_restrict_strips_paid_status(self) -> None:
        profile = UserProfile.objects.create(
            platform="bale", user_id=TARGET, role=str(UserRole.PREMIUM), is_premium=True
        )
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", MAIN, f"/admin_restrict {TARGET} نقض قوانین")
        profile.refresh_from_db()
        assert profile.is_premium is False
        assert profile.role == str(UserRole.FREE)
        assert AdminAuditLog.objects.filter(action="restrict").exists() is True

    def test_restrict_never_demotes_an_admin(self) -> None:
        UserProfile.objects.create(
            platform="bale", user_id=TARGET, role=str(UserRole.ADMIN), is_premium=True
        )
        with patch("apps.platforms.registry.get_connector"):
            restrictions.apply_restriction(
                platform="bale", admin_id=MAIN, target=TARGET, kind="restrict", reason="تست"
            )
        profile = UserProfile.objects.get(user_id=TARGET)
        assert profile.role == str(UserRole.ADMIN)

    def test_unban_lifts_the_ban_and_is_audited(self) -> None:
        UserProfile.objects.create(platform="bale", user_id=TARGET, is_banned=True, ban_reason="x")
        handler, _sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", MAIN, f"/admin_unban {TARGET} تبرئه شد")
        assert UserProfile.objects.get(user_id=TARGET).is_banned is False
        assert AdminAuditLog.objects.filter(action="unban").exists() is True

    def test_negative_wallet_edit_is_a_fine_and_alerts(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id=TARGET, platform="bale", amount=5000)
        handler, _sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, f"/admin_wallet {TARGET} -2000 جریمه تخلف")
        assert WalletService.balance_of(user_id=TARGET, platform="bale") == 3000
        row = AdminAuditLog.objects.get(action="fine")
        assert row.reason == "جریمه تخلف"
        assert "جریمه مالی" in conn.return_value.send_message.call_args[0][1]

    def test_fine_of_a_non_positive_amount_is_refused(self) -> None:
        with pytest.raises(restrictions.RestrictionError):
            restrictions.apply_restriction(
                platform="bale", admin_id=MAIN, target=TARGET, kind="fine", reason="تست", amount=0
            )

    def test_short_reason_is_refused(self) -> None:
        with pytest.raises(restrictions.RestrictionError):
            restrictions.require_reason("  x ")

    def test_sub_admin_cannot_delete_users(self) -> None:
        add_sub("users")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, f"/admin_delete_user {TARGET}")
        assert PendingApproval.objects.filter(action=CriticalAction.DELETE_USER).count() == 0
        assert "مدیر اصلی" in sent[-1]

    def test_owner_still_deletes_users(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_delete_user {TARGET}")
        assert "حذف شد" in sent[-1]

    def test_audit_log_is_rendered_for_the_panel(self) -> None:
        with patch("apps.platforms.registry.get_connector"):
            restrictions.apply_restriction(
                platform="bale", admin_id=MAIN, target=TARGET, kind="ban", reason="اسپم"
            )
        report = restrictions.audit_lines()
        assert "اسپم" in report and TARGET in report


class TestGlobalToggles:
    """Maintenance kill switch, sales window and per-admin permission flips."""

    def test_defaults_keep_the_bot_running_and_selling(self) -> None:
        from apps.core import bot_settings

        assert bot_settings.maintenance_enabled() is False
        assert bot_settings.sales_open() is True
        assert bot_settings.maintenance_message() == bot_settings.DEFAULT_MAINTENANCE_MESSAGE

    def test_owner_can_flip_maintenance(self) -> None:
        from apps.core import bot_settings

        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_maintenance on")
        assert bot_settings.maintenance_enabled() is True
        assert bot_settings.maintenance_message() == (
            "⚠️ ربات در حال حاضر جهت به‌روزرسانی سیستم موقتاً از دسترس خارج است."
        )
        handler.handle_command("1", MAIN, "/admin_maintenance off")
        assert bot_settings.maintenance_enabled() is False

    def test_custom_maintenance_message_is_stored(self) -> None:
        from apps.core import bot_settings

        handler, _sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_maintenance on به‌روزرسانی فوری")
        assert bot_settings.maintenance_message() == "به‌روزرسانی فوری"

    def test_sub_admin_cannot_touch_global_settings(self) -> None:
        from apps.core import bot_settings

        add_sub("settings")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, "/admin_maintenance on")
        handler.handle_command("1", SUB, "/admin_sales off")
        assert bot_settings.maintenance_enabled() is False
        assert bot_settings.sales_open() is True
        assert all("مدیر اصلی" in text for text in sent)

    def test_sub_admin_with_sales_permission_may_flip_the_window(self) -> None:
        """``sales.manage`` is a routine permission, not an owner-only one."""
        from apps.core import bot_settings

        add_sub("sales.manage")
        handler, sent = make_handler()

        handler.handle_command("1", SUB, "/admin_sales off")
        assert bot_settings.sales_open() is False
        handler.handle_command("1", SUB, "/admin_sales on")
        assert bot_settings.sales_open() is True
        assert AdminAuditLog.objects.filter(action="sales_closed", admin_id=SUB).exists()
        assert AdminAuditLog.objects.filter(action="sales_opened", admin_id=SUB).exists()
        assert sent[0].startswith("⏸")

    def test_sub_admin_without_sales_permission_is_refused(self) -> None:
        from apps.core import bot_settings

        add_sub("stats")
        handler, sent = make_handler()

        handler.handle_command("1", SUB, "/admin_sales off")

        assert bot_settings.sales_open() is True
        assert not AdminAuditLog.objects.filter(action="sales_closed").exists()
        assert "sales.manage" in sent[-1]

    def test_sales_change_alerts_the_owner(self) -> None:
        handler, _sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, "/admin_sales off")
        text = conn.return_value.send_message.call_args[0][1]
        assert str(MAIN) in conn.return_value.send_message.call_args[0][0]
        assert "بستن فروش" in text

    def test_maintenance_gate_answers_the_webhook(self) -> None:
        from apps.bridge.views import BasePlatformWebhookAPIView, TelegramWebhookAPIView
        from apps.core import bot_settings

        bot_settings.set_maintenance(enabled=True, updated_by=MAIN)
        view = TelegramWebhookAPIView()
        data = {"message": {"chat": {"id": "7"}, "from": {"id": "9"}, "text": "/start"}}
        with patch.object(BasePlatformWebhookAPIView, "_notify") as notify:
            assert view._gate_update(data) == "maintenance"  # noqa: SLF001
            notify.assert_called_once()
            assert "به‌روزرسانی" in notify.call_args[0][2]

    def test_maintenance_never_gates_the_owner_or_payments(self) -> None:
        from apps.bridge.views import TelegramWebhookAPIView
        from apps.core import bot_settings
        from apps.core.permissions import main_admin_id

        bot_settings.set_maintenance(enabled=True, updated_by=MAIN)
        view = TelegramWebhookAPIView()
        owner = {
            "message": {
                "chat": {"id": "1"},
                "from": {"id": main_admin_id("telegram")},
                "text": "/status",
            }
        }
        paid = {"message": {"successful_payment": {"total_amount": 10}}}
        assert view._gate_update(owner) == ""  # noqa: SLF001
        assert view._gate_update(paid) == ""  # noqa: SLF001

    def test_banned_user_is_gated(self) -> None:
        from apps.bridge.views import TelegramWebhookAPIView

        UserProfile.objects.create(platform="telegram", user_id="9", is_banned=True)
        view = TelegramWebhookAPIView()
        data = {"message": {"chat": {"id": "7"}, "from": {"id": "9"}, "text": "/help"}}
        with patch("apps.bridge.views.get_command_handler") as handler:
            assert view._gate_update(data) == "banned"  # noqa: SLF001
            handler.return_value.send_message.assert_called_once()
            assert "مسدود" in handler.return_value.send_message.call_args[0][1]

    def test_sales_window_closes_purchases(self) -> None:
        from apps.core import bot_settings

        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_sales off")
        assert bot_settings.sales_open() is False
        handler.handle_command("1", "4242", "/subscribe pro")
        assert "بسته" in sent[-1]

    def test_sales_window_reopens(self) -> None:
        from apps.core import bot_settings

        bot_settings.set_sales(open_=False, updated_by=MAIN)
        handler, _sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_sales on")
        assert bot_settings.sales_open() is True

    def test_owner_toggles_a_sub_admin_permission(self) -> None:
        add_sub("stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perm_toggle {SUB} wallet")
        record = AdminService.get(SUB, "bale")
        assert record is not None and "wallet" in record.permissions
        handler.handle_command("1", MAIN, f"/admin_perm_toggle {SUB} wallet")
        record = AdminService.get(SUB, "bale")
        assert record is not None and "wallet" not in record.permissions

    def test_sub_admin_cannot_toggle_permissions(self) -> None:
        add_sub("admins")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, f"/admin_perm_toggle {SUB} wallet")
        record = AdminService.get(SUB, "bale")
        assert record is not None and "wallet" not in record.permissions
        assert "مدیر اصلی" in sent[-1]

    def test_unknown_permission_is_refused(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perm_toggle {SUB} root")
        assert "نامعتبر" in sent[-1]


class TestOwnerNotifications:
    """Every material admin change is audited *and* reported to the owner."""

    def test_maintenance_flip_is_audited_and_alerts(self) -> None:
        handler, _sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, "/admin_maintenance on")
        assert AdminAuditLog.objects.filter(action="maintenance_on", admin_id=MAIN).exists()
        assert "فعال‌سازی حالت تعمیر" in conn.return_value.send_message.call_args[0][1]

    def test_plan_creation_is_audited_and_alerts(self) -> None:
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, "/admin_plan_create sem نیم‌سال 200000 180")
        assert "ساخته شد" in sent[-1]
        row = AdminAuditLog.objects.get(action="plan_create", target_id="sem")
        assert row.admin_id == MAIN
        assert "ایجاد پلن" in conn.return_value.send_message.call_args[0][1]

    def test_subscription_grant_is_audited_and_alerts(self) -> None:
        from apps.subscriptions.models import Plan

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, "/admin_grant 424242 pro")
        assert "فعال شد" in sent[-1]
        assert AdminAuditLog.objects.filter(
            action="subscription_granted", target_id="424242"
        ).exists()
        assert "اعطای اشتراک" in conn.return_value.send_message.call_args[0][1]

    def test_user_deletion_is_audited_and_alerts(self) -> None:
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, f"/admin_delete_user {TARGET}")
        assert "حذف شد" in sent[-1]
        assert AdminAuditLog.objects.filter(action="user_deleted", target_id=TARGET).exists()
        assert "حذف کاربر" in conn.return_value.send_message.call_args[0][1]

    def test_a_failed_action_never_notifies(self) -> None:
        """No change means no "completed" alert — the guard runs first."""
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", SUB, "/admin_sales off")
        assert "sales.manage" in sent[-1]
        assert not AdminAuditLog.objects.filter(action="sales_closed").exists()
        conn.return_value.send_message.assert_not_called()

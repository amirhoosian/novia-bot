"""Tests for the admin panel: hierarchy, permissions and the approval flow."""

from unittest.mock import patch

import pytest

from apps.adminpanel.executors import get_executor
from apps.adminpanel.keyboards import (
    admin_keyboard,
    admin_menu_text,
    approval_buttons,
    permission_keys_from_labels,
)
from apps.adminpanel.models import (
    AdminRole,
    AdminUser,
    ApprovalStatus,
    CriticalAction,
    PendingApproval,
)
from apps.adminpanel.services import AdminError, AdminService, normalize_permissions
from apps.bridge.commands import BaleCommandHandler
from config.feature_flags import FEATURE_FLAGS

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def bale_as_active_platform(monkeypatch):
    """This suite exercises the admin logic on the Bale identity.

    The main admin id is per platform, and the active platform is now Telegram,
    so the platform is pinned here to keep ``MAIN`` meaningful. The Telegram
    identity is covered by ``tests/test_telegram_webhook.py``.
    """
    monkeypatch.setenv("ACTIVE_PLATFORM", "bale")
    monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")


MAIN = "259162804"
SUB = "111111"


def make_handler() -> tuple[BaleCommandHandler, list[str]]:
    """Build a Bale handler that records outgoing messages."""
    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    sent: list[str] = []
    handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    return handler, sent


class TestAdminHierarchy:
    """Main admin = full power, sub-admin = only granted permissions."""

    def test_ensure_main_admin_is_idempotent(self) -> None:
        first = AdminService.ensure_main_admin()
        second = AdminService.ensure_main_admin()
        assert first.pk == second.pk
        assert first.role == AdminRole.MAIN

    def test_main_admin_has_every_permission(self) -> None:
        from apps.core.permissions import ALL_PERMISSIONS

        for perm in ALL_PERMISSIONS:
            assert AdminService.has_permission(MAIN, perm)

    def test_non_admin_has_no_permission(self) -> None:
        assert not AdminService.has_permission("999", "wallet")
        assert not AdminService.is_admin("999")

    def test_sub_admin_permissions(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="wallet,stats")
        assert AdminService.has_permission(SUB, "wallet")
        assert not AdminService.has_permission(SUB, "broadcast")

    def test_add_sub_admin_rejects_main_id(self) -> None:
        with pytest.raises(AdminError):
            AdminService.add_sub_admin(user_id=MAIN, added_by=MAIN)

    def test_add_sub_admin_twice(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        with pytest.raises(AdminError):
            AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")

    def test_remove_sub_admin(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        assert AdminService.remove_admin(user_id=SUB) is True
        assert not AdminService.is_admin(SUB)

    def test_main_admin_cannot_be_removed(self) -> None:
        AdminService.ensure_main_admin()
        with pytest.raises(AdminError):
            AdminService.remove_admin(user_id=MAIN)

    def test_set_permissions(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        new = AdminService.set_permissions(user_id=SUB, permissions="wallet users")
        assert new == ["users", "wallet"]

    def test_set_permissions_on_main_is_forbidden(self) -> None:
        AdminService.ensure_main_admin()
        with pytest.raises(AdminError):
            AdminService.set_permissions(user_id=MAIN, permissions="stats")

    def test_normalize_permissions_filters_unknown(self) -> None:
        assert normalize_permissions("stats,bogus, wallet") == ["stats", "wallet"]
        assert normalize_permissions(["wallet", "wallet"]) == ["wallet"]
        assert normalize_permissions(None) == []

    def test_inactive_admin_loses_permissions(self) -> None:
        admin = AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="wallet")
        admin.is_active = False
        admin.save()
        assert not AdminService.has_permission(SUB, "wallet")

    def test_normalize_permissions_keeps_granular_keys(self) -> None:
        """The granular vocabulary the system checks is not dropped."""
        assert normalize_permissions(["users.view", "stats"]) == ["stats", "users.view"]
        assert normalize_permissions("users.view,wallet.adjust") == [
            "users.view",
            "wallet.adjust",
        ]
        # Owner-only keys are never stored on a sub-admin row.
        assert normalize_permissions(["admins.manage", "users.view"]) == ["users.view"]
        assert normalize_permissions("stats,bogus, wallet") == ["stats", "wallet"]

    def test_granting_a_granular_permission_reaches_the_identity(self) -> None:
        """A key the rest of the system checks survives the whole path."""
        from apps.adminpanel.auth import AdminAuth

        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="users.view")

        identity = AdminAuth.resolve(user_id=SUB, platform="bale")
        assert identity.can("users.view") is True
        assert identity.can("wallet.view") is False

    def test_a_removed_admin_can_be_added_back(self) -> None:
        """Removal is a soft delete and must not block a later re-add."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        assert AdminService.remove_admin(user_id=SUB) is True
        assert not AdminService.is_admin(SUB)

        admin = AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="users.view")

        assert admin.is_active is True
        assert admin.permissions == ["users.view"]
        assert AdminService.is_admin(SUB) is True

    def test_changing_permissions_keeps_the_other_vocabulary(self) -> None:
        """A new grant never wipes the keys already stored on the row."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="users.view")

        new = AdminService.set_permissions(user_id=SUB, permissions=["stats", "users.view"])

        assert new == ["stats", "users.view"]


class TestApprovalFlow:
    """Critical actions need the main admin's [✅ تایید]."""

    def test_critical_actions_are_marked(self) -> None:
        for action in (
            CriticalAction.WALLET_EDIT,
            CriticalAction.PLAN_DELETE,
            CriticalAction.ADMIN_ADD,
        ):
            assert AdminService.is_critical(action.value)

    def test_request_approval_creates_pending(self) -> None:
        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE,
            requested_by=SUB,
            description="حذف پلن test",
            payload={"code": "test"},
        )
        assert approval.status == ApprovalStatus.PENDING
        assert AdminService.pending_approvals()[0].pk == approval.pk

    def test_only_main_admin_can_decide(self) -> None:
        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE,
            requested_by=SUB,
            description="x",
        )
        message = AdminService.decide(approval_id=approval.pk, approved=True, decided_by=SUB)
        assert "فقط مدیر اصلی" in message
        approval.refresh_from_db()
        assert approval.status == ApprovalStatus.PENDING

    def test_approve_runs_executor(self) -> None:
        from apps.subscriptions.models import Plan

        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE,
            requested_by=SUB,
            description="x",
            payload={"code": "test"},
        )
        Plan.objects.create(code="test", title="تست", price=100)
        message = AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.PLAN_DELETE.value),
        )
        assert "✅" in message
        assert not Plan.objects.filter(code="test").exists()
        approval.refresh_from_db()
        assert approval.status == ApprovalStatus.APPROVED

    def test_reject_skips_executor(self) -> None:
        from apps.subscriptions.models import Plan

        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE,
            requested_by=SUB,
            description="x",
            payload={"code": "test"},
        )
        Plan.objects.create(code="test", title="تست", price=100)
        message = AdminService.decide(
            approval_id=approval.pk,
            approved=False,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.PLAN_DELETE.value),
        )
        assert "رد شد" in message
        assert Plan.objects.filter(code="test").exists()
        approval.refresh_from_db()
        assert approval.status == ApprovalStatus.REJECTED

    def test_decide_twice(self) -> None:
        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE, requested_by=SUB, description="x"
        )
        AdminService.decide(approval_id=approval.pk, approved=True, decided_by=MAIN)
        message = AdminService.decide(approval_id=approval.pk, approved=True, decided_by=MAIN)
        assert "قبلاً" in message

    def test_wallet_edit_executor(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="7", amount=1000)
        approval = AdminService.request_approval(
            action=CriticalAction.WALLET_EDIT,
            requested_by=SUB,
            description="x",
            payload={"user_id": "7", "amount": "500"},
        )
        AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.WALLET_EDIT.value),
        )
        assert WalletService.balance_of(user_id="7") == 1500

    def test_plan_create_executor(self) -> None:
        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_CREATE,
            requested_by=SUB,
            description="x",
            payload={
                "code": "sem",
                "title": "نیم‌سال",
                "price": 200000,
                "duration_days": 180,
            },
        )
        AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.PLAN_CREATE.value),
        )
        from apps.subscriptions.models import Plan

        assert Plan.objects.filter(code="sem").exists()

    def test_delete_user_executor(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="8", amount=100)
        approval = AdminService.request_approval(
            action=CriticalAction.DELETE_USER,
            requested_by=SUB,
            description="x",
            payload={"user_id": "8"},
        )
        AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.DELETE_USER.value),
        )
        assert WalletService.history(user_id="8") == []

    def test_grant_approval_activates_the_requested_plan(self) -> None:
        """``/admin_grant`` queues a *grant*, not a toggle — see the payload."""
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        approval = AdminService.request_approval(
            action=CriticalAction.TOGGLE_SUBSCRIPTION,
            requested_by=SUB,
            description="اعطای اشتراک به 42",
            payload={"user_id": "42", "plan_code": "pro", "grant": True},
        )

        message = AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.TOGGLE_SUBSCRIPTION.value),
        )

        assert "✅" in message
        subscription = SubscriptionService.get(user_id="42")
        assert subscription is not None
        assert subscription.is_active is True
        assert subscription.plan is not None and subscription.plan.code == "pro"

    def test_grant_approval_without_a_plan_grants_the_free_one(self) -> None:
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        Plan.objects.create(code="free", title="رایگان", price=0, is_default=True)
        approval = AdminService.request_approval(
            action=CriticalAction.TOGGLE_SUBSCRIPTION,
            requested_by=SUB,
            description="اعطای اشتراک رایگان",
            payload={"user_id": "43", "plan_code": "", "grant": True},
        )

        message = AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.TOGGLE_SUBSCRIPTION.value),
        )

        assert "✅" in message
        assert SubscriptionService.get(user_id="43") is not None

    def test_toggle_approval_still_toggles(self) -> None:
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        SubscriptionService.activate(user_id="44", plan=plan)
        approval = AdminService.request_approval(
            action=CriticalAction.TOGGLE_SUBSCRIPTION,
            requested_by=SUB,
            description="تغییر وضعیت",
            payload={"user_id": "44"},
        )

        message = AdminService.decide(
            approval_id=approval.pk,
            approved=True,
            decided_by=MAIN,
            executor=get_executor(CriticalAction.TOGGLE_SUBSCRIPTION.value),
        )

        assert "غیرفعال" in message
        assert SubscriptionService.get(user_id="44").is_active is False

    def test_approval_buttons(self) -> None:
        buttons = approval_buttons(42)
        assert buttons[0][1] == "appr:ok:42"
        assert buttons[1][1] == "appr:no:42"


class TestAdminCallback:
    """The inline [✅ تایید] [❌ رد] buttons route correctly."""

    def test_approve_button(self) -> None:
        from apps.adminpanel.callbacks import handle_approval_callback

        approval = AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE,
            requested_by=SUB,
            description="x",
            payload={"code": "gone"},
        )
        with patch("apps.adminpanel.callbacks.get_connector") as conn:
            handle_approval_callback(
                platform="bale",
                callback_data=f"appr:ok:{approval.pk}",
                callback_query_id="cb1",
                user_id=MAIN,
                chat_id="1",
            )
            assert conn.return_value.send_message.called
        approval.refresh_from_db()
        assert approval.status == ApprovalStatus.APPROVED

    def test_bad_callback_data(self) -> None:
        from apps.adminpanel.callbacks import handle_approval_callback

        with patch("apps.adminpanel.callbacks.get_connector") as conn:
            handle_approval_callback(
                platform="bale",
                callback_data="appr:ok:abc",
                callback_query_id="cb1",
                user_id=MAIN,
                chat_id="1",
            )
            conn.return_value.send_message.assert_called()


class TestAdminCommands:
    """/admin and the admin_* commands."""

    def test_admin_denied_for_normal_user(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "999", "/admin")
        assert "دسترسی" in sent[0]

    def test_admin_menu_for_main(self, monkeypatch) -> None:
        """The legacy reply keyboard is still what the owner gets when the
        inline glass-button panel (``ADMIN_INLINE``) is switched off."""
        monkeypatch.setitem(FEATURE_FLAGS, "ADMIN_INLINE", False)
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", MAIN, "/admin")
        assert "پنل مدیریت" in sent[0]

    def test_menu_label_routes_to_section(self) -> None:
        handler, sent = make_handler()
        assert handler.handle_admin_menu_text("1", MAIN, "📊 آمار") is True
        assert "آمار کلی" in sent[0]

    def test_menu_label_unknown_text(self) -> None:
        handler, sent = make_handler()
        assert handler.handle_admin_menu_text("1", MAIN, "سلام") is False

    def test_sub_admin_can_access_permitted_section(self) -> None:
        """A sub-admin with a specific permission can access that section."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        result = handler.handle_admin_menu_text("1", SUB, "📊 آمار")
        assert result is True
        assert "آمار کلی" in sent[0]

    def test_menu_label_denied_for_sub_admin(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        assert handler.handle_admin_menu_text("1", SUB, "📣 پیام") is True
        assert "دسترسی" in sent[0]

    def test_sub_admin_menu_is_limited(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        keyboard = admin_keyboard(["stats"])
        assert keyboard == [["📊 آمار"]]

    def test_main_keyboard_has_every_section(self) -> None:
        keyboard = admin_keyboard(None)
        labels = [label for row in keyboard for label in row]
        assert "📊 آمار" in labels
        assert "🛡 ادمین" in labels
        assert "⚙️ تنظیمات" in labels

    def test_permission_keys_from_labels(self) -> None:
        assert permission_keys_from_labels(["📊 آمار", "nope"]) == ["stats"]

    def test_admin_menu_text_for_no_permissions(self) -> None:
        assert "هیچ دسترسی" in admin_menu_text([])

    def test_admin_add_by_main(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_add 12345 stats,wallet")
        assert "اضافه شد" in sent[0]
        assert AdminUser.objects.filter(user_id="12345").exists()

    def test_admin_add_usage(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_add")
        assert "نحوه استفاده" in sent[0]

    def test_admin_add_duplicate(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_add {SUB} stats")
        assert "از قبل مدیر" in sent[0]

    def test_admin_add_accepts_granular_permissions(self) -> None:
        """``/admin_add`` stores the key the WebApp and the panel actually check."""
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_add 999 users.view")
        assert "users.view" in sent[0]
        assert AdminUser.objects.get(user_id="999").permissions == ["users.view"]

    def test_admin_add_after_remove_reactivates_the_admin(self) -> None:
        """A removed admin comes back instead of staying blocked forever."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_remove {SUB}")
        handler.handle_command("1", MAIN, f"/admin_add {SUB} users.view")

        assert "حذف شد" in sent[0]
        assert "اضافه شد" in sent[1]
        record = AdminUser.objects.get(user_id=SUB)
        assert record.is_active is True
        assert record.permissions == ["users.view"]

    def test_admin_perm_toggle_accepts_a_granular_key(self) -> None:
        """The toggle speaks the same vocabulary as ``/admin_perms``."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="users.view")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perm_toggle {SUB} wallet.adjust")

        assert "فعال شد" in sent[0]
        assert AdminUser.objects.get(user_id=SUB).permissions == ["users.view", "wallet.adjust"]

    def test_admin_perm_toggle_never_stores_an_owner_only_key(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perm_toggle {SUB} admins.manage")

        assert "فقط برای مالک" in sent[-1]

    def test_admin_add_by_sub_admin_is_denied(self) -> None:
        """A sub-admin can never create admins — not even by asking."""
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="admins")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, "/admin_add 555 wallet")
        assert PendingApproval.objects.filter(action=CriticalAction.ADMIN_ADD).count() == 0
        assert AdminUser.objects.filter(user_id="555").exists() is False
        assert "مدیر اصلی" in sent[-1]

    def test_admin_remove(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_remove {SUB}")
        assert "حذف شد" in sent[0]

    def test_admin_perms(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perms {SUB} wallet users")
        assert "wallet" in sent[0]
        assert AdminUser.objects.get(user_id=SUB).permissions == ["users", "wallet"]

    def test_admin_perms_clear(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="stats")
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, f"/admin_perms {SUB} -")
        assert AdminUser.objects.get(user_id=SUB).permissions == []

    def test_admin_toggle_subscription(self) -> None:
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        SubscriptionService.activate(user_id="77", plan=plan)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_toggle_subscription 77")
        assert "غیرفعال" in sent[0]

    def test_admin_toggle_requires_permission(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "999", "/admin_toggle_subscription 77")
        assert "دسترسی" in sent[0]

    def test_admin_grant(self) -> None:
        from apps.subscriptions.models import Plan

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_grant 88 pro")
        assert "فعال شد" in sent[0]

    def test_admin_grant_free(self) -> None:
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        Plan.objects.create(code="free", title="رایگان", price=0, is_default=True)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_grant 89")
        assert SubscriptionService.get(user_id="89") is not None

    def test_admin_discount(self) -> None:
        from apps.subscriptions.models import Discount

        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_discount welcome 20 خوش‌آمد")
        assert Discount.objects.filter(code="welcome", percent=20).exists()

    def test_admin_discount_invalid_percent(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_discount bad 200")
        assert "بین ۰ تا ۱۰۰" in sent[0]

    def test_admin_plan_create(self) -> None:
        from apps.subscriptions.models import Plan

        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_create sem نیم‌سال 200000 180")
        assert Plan.objects.filter(code="sem").exists()

    def test_admin_plan_create_by_sub_is_denied(self) -> None:
        """Pricing is owner-only: a sub-admin is refused outright."""
        from apps.subscriptions.models import Plan

        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="plans")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, "/admin_plan_create sem نیم‌سال 200000 180")
        assert PendingApproval.objects.filter(action=CriticalAction.PLAN_CREATE).count() == 0
        assert Plan.objects.filter(code="sem").exists() is False
        assert "مدیر اصلی" in sent[-1]

    def test_admin_plan_create_bad_number(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_create sem عنوان abc 180")
        assert "عدد" in sent[0]

    def test_admin_plan_edit(self) -> None:
        from apps.subscriptions.models import Plan

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_edit pro price=40000")
        assert Plan.objects.get(code="pro").price == 40000

    def test_admin_plan_edit_bad_format(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_edit pro price")
        assert "نامعتبر" in sent[0]

    def test_admin_plan_edit_unknown_field(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_edit pro code=x")
        assert "مجاز نیست" in sent[0]

    def test_admin_plan_delete(self) -> None:
        from apps.subscriptions.models import Plan

        Plan.objects.create(code="tmp", title="موقت", price=10)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_delete tmp")
        assert not Plan.objects.filter(code="tmp").exists()

    def test_admin_plan_delete_blocked_when_in_use(self) -> None:
        from apps.subscriptions.models import Plan
        from apps.subscriptions.services import SubscriptionService

        plan = Plan.objects.create(code="used", title="مورد استفاده", price=10)
        SubscriptionService.activate(user_id="5", plan=plan)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_plan_delete used")
        assert "فعال است" in sent[0]

    def test_admin_user_info(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="1234", amount=5000)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_user_info 1234")
        # The card is the layout required by the Telegram admin spec: an id line
        # plus the wallet balance. A user with no profile row (only a wallet)
        # must still be inspectable.
        assert "<code>1234</code>" in sent[0]
        assert "5,000" in sent[0]

    def test_admin_user_info_requires_permission(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", "999", "/admin_user_info 1234")
        assert "دسترسی" in sent[0]

    def test_admin_wallet_edit(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="42", amount=1000)
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", MAIN, "/admin_wallet 42 500 شارژ دستی")
        assert WalletService.balance_of(user_id="42") == 1500

    def test_admin_wallet_edit_without_reason_is_refused(self) -> None:
        """Money cannot move anonymously: the reason is mandatory."""
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="42", amount=1000)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_wallet 42 500")
        assert WalletService.balance_of(user_id="42") == 1000
        assert "دلیل" in sent[0]

    def test_admin_wallet_edit_by_sub_queues_approval(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="wallet")
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", SUB, "/admin_wallet 42 500 تصحیح موجودی")
        assert PendingApproval.objects.filter(action=CriticalAction.WALLET_EDIT).count() == 1

    def test_admin_broadcast(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="11", amount=1)
        handler, sent = make_handler()
        with patch("apps.platforms.registry.get_connector") as conn:
            handler.handle_command("1", MAIN, "/admin_broadcast سلام")
            assert conn.return_value.send_message.called
        conn.return_value.send_message.assert_any_call("11", "📣 سلام")
        assert "پیام ارسال شد" in sent[0]

    def test_admin_broadcast_requires_text(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_broadcast")
        assert "نحوه استفاده" in sent[0]

    def test_admin_delete_user(self) -> None:
        from apps.wallet.services import WalletService

        WalletService.deposit(user_id="66", amount=1)
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_delete_user 66")
        assert WalletService.history(user_id="66") == []

    def test_admin_approvals_empty(self) -> None:
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_approvals")
        assert "هیچ درخواست" in sent[0]

    def test_admin_approvals_list(self) -> None:
        AdminService.request_approval(
            action=CriticalAction.PLAN_DELETE, requested_by=SUB, description="حذف پلن"
        )
        handler, sent = make_handler()
        handler.handle_command("1", MAIN, "/admin_approvals")
        assert "در انتظار تایید" in sent[0]

    def test_admin_approvals_denied_for_sub(self) -> None:
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="plans")
        handler, sent = make_handler()
        handler.handle_command("1", SUB, "/admin_approvals")
        assert "دسترسی" in sent[0]

    def test_stats_overview_is_persian(self) -> None:
        assert "آمار کلی" in AdminService.overview()


class TestSubscriptionApprovalsAndPlatform:
    """The grant path a sub-admin starts, and the per-platform owner rule."""

    def test_sub_admin_grant_queues_a_grant_payload(self) -> None:
        from apps.subscriptions.models import Plan

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        AdminService.add_sub_admin(user_id=SUB, added_by=MAIN, permissions="subscription")
        handler, sent = make_handler()

        with patch("apps.platforms.registry.get_connector"):
            handler.handle_command("1", SUB, "/admin_grant 42 pro")

        approval = PendingApproval.objects.filter(action=CriticalAction.TOGGLE_SUBSCRIPTION).first()
        assert approval is not None
        assert approval.payload.get("grant") is True
        assert approval.payload.get("plan_code") == "pro"
        assert "انتظار" in sent[-1]

    def test_owner_check_is_scoped_to_the_command_platform(self, monkeypatch) -> None:
        """The Bale owner is the owner on Bale — even when Telegram is active."""
        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "999")
        handler, sent = make_handler()  # platform_name == "bale"

        handler.handle_command("1", "999", "/admin_add 555 stats")

        assert AdminService.get("555", "bale") is not None
        assert all(not text.startswith("⛔️") for text in sent)

    def test_owner_of_another_platform_has_no_power_here(self, monkeypatch) -> None:
        """The Telegram id must never gain owner powers on Bale."""
        monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "999")
        handler, sent = make_handler()

        handler.handle_command("1", "1008962574", "/admin_add 556 stats")

        assert AdminService.get("556", "bale") is None
        assert "مدیر اصلی" in sent[-1]

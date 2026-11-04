"""Shared Admin domain services: user search, mutations, audit, wallet.

These tests prove that the administrative operations are authorized, audited
and go through the real wallet layer — regardless of which interface called
them.
"""

from __future__ import annotations

import pytest

from apps.adminpanel.auth import AdminAuth, AuthorizationError
from apps.adminpanel.domain import AdminError, AdminService
from apps.users.models import UserProfile
from apps.wallet.services import WalletService

pytestmark = pytest.mark.django_db

OWNER = "1008962574"
SUB_ADMIN = "555001"
TARGET = "4242"
PLATFORM = "telegram"


@pytest.fixture
def owner_identity():
    """The resolved owner identity."""
    return AdminAuth.resolve(user_id=OWNER, platform=PLATFORM)


@pytest.fixture
def admin_identity():
    """A sub-admin with users + wallet permissions."""
    from apps.adminpanel.models import AdminRole, AdminUser

    AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users", "wallet"],
        is_active=True,
    )
    return AdminAuth.resolve(user_id=SUB_ADMIN, platform=PLATFORM)


@pytest.fixture
def target_user():
    """A registered target user."""
    return UserProfile.objects.create(
        platform=PLATFORM,
        user_id=TARGET,
        username="ali",
        first_name="Ali",
        last_name="Rezaei",
        role="free",
    )


@pytest.fixture
def free_plan():
    """The seeded free plan (``grant_free`` needs it)."""
    from apps.subscriptions.models import Plan

    plan, _ = Plan.objects.get_or_create(
        code="free",
        defaults={"title": "رایگان", "price": 0, "duration_days": 30, "is_default": True},
    )
    return plan


# --- search -----------------------------------------------------------------


def test_search_by_numeric_id(target_user) -> None:
    rows = AdminService.search_users(query=TARGET, platform=PLATFORM)
    assert [r["user_id"] for r in rows] == [TARGET]


def test_search_by_at_username(target_user) -> None:
    rows = AdminService.search_users(query="@ali", platform=PLATFORM)
    assert [r["user_id"] for r in rows] == [TARGET]


def test_search_by_username_without_at(target_user) -> None:
    rows = AdminService.search_users(query="ali", platform=PLATFORM)
    assert [r["user_id"] for r in rows] == [TARGET]


def test_search_by_name(target_user) -> None:
    rows = AdminService.search_users(query="Rezaei", platform=PLATFORM)
    assert [r["user_id"] for r in rows] == [TARGET]


def test_search_empty_query_returns_nothing(target_user) -> None:
    assert AdminService.search_users(query="", platform=PLATFORM) == []


def test_search_no_match_returns_empty(target_user) -> None:
    assert AdminService.search_users(query="nobody", platform=PLATFORM) == []


def test_search_finds_wallet_only_user() -> None:
    """A user with a wallet but no profile is still found by numeric id."""
    WalletService.get_wallet(user_id="314159", platform=PLATFORM)
    rows = AdminService.search_users(query="314159", platform=PLATFORM)
    assert [r["user_id"] for r in rows] == ["314159"]


def test_search_stays_on_the_requested_platform(target_user) -> None:
    """A profile of another platform with the same username never leaks in."""
    UserProfile.objects.create(platform="bale", user_id="777000", username="ali", first_name="Ali")

    rows = AdminService.search_users(query="ali", platform=PLATFORM)

    assert [r["user_id"] for r in rows] == [TARGET]


def test_a_digit_query_matches_an_exact_identifier(target_user) -> None:
    """Ids are identifiers, not substrings — ``4242`` never returns ``142424``."""
    UserProfile.objects.create(platform=PLATFORM, user_id="142424", username="shadow")

    rows = AdminService.search_users(query=TARGET, platform=PLATFORM)

    assert [r["user_id"] for r in rows] == [TARGET]


def test_the_listing_and_the_precise_lookup_agree(target_user) -> None:
    """Both tiers of the shared rules point at the same user for one query."""
    from apps.adminpanel.crm import resolve as crm_resolve

    for query in (TARGET, "@ali", "ali"):
        rows = AdminService.search_users(query=query, platform=PLATFORM)
        profile = crm_resolve(query, platform=PLATFORM)
        assert profile is not None, query
        assert rows[0]["user_id"] == profile.user_id, query


def test_resolve_profile_is_precise_and_platform_scoped(target_user) -> None:
    """The CRM lookup is id/username only, on one platform, never on blank."""
    UserProfile.objects.create(platform="bale", user_id="888000", username="ali")

    assert AdminService.resolve_profile(query="@ali", platform=PLATFORM).user_id == TARGET
    assert AdminService.resolve_profile(query="ali", platform=PLATFORM).user_id == TARGET
    assert AdminService.resolve_profile(query="888000", platform=PLATFORM) is None
    assert AdminService.resolve_profile(query="   ", platform=PLATFORM) is None


# --- profile ----------------------------------------------------------------


def test_snapshot_reports_real_figures(target_user) -> None:
    from apps.payments.models import PaymentRequest, PaymentRequestStatus
    from apps.subscriptions.models import Plan

    plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
    PaymentRequest.objects.create(
        user_id=TARGET,
        platform=PLATFORM,
        plan=plan,
        amount=50000,
        status=PaymentRequestStatus.APPROVED,
    )
    WalletService.deposit(user_id=TARGET, amount=120000, platform=PLATFORM)

    snap = AdminService.snapshot(user_id=TARGET, platform=PLATFORM)
    assert snap.balance == 120000
    assert snap.total_paid == 50000
    assert snap.purchase_count == 1
    assert snap.username == "ali"
    assert snap.name  # display name is populated


def test_snapshot_unknown_user_raises() -> None:
    with pytest.raises(AdminError):
        AdminService.snapshot(user_id="0000", platform=PLATFORM)


# --- wallet adjustment ------------------------------------------------------


def test_admin_can_adjust_balance(admin_identity, target_user) -> None:
    result = AdminService.adjust_balance(
        actor=admin_identity, user_id=TARGET, amount=50000, reason="جبران"
    )
    assert result == 50000
    assert WalletService.balance_of(user_id=TARGET, platform=PLATFORM) == 50000


def test_balance_adjustment_requires_permission(owner_identity, target_user) -> None:
    """An identity without wallet.adjust is rejected."""
    from apps.adminpanel.models import AdminRole, AdminUser
    from apps.adminpanel.permissions import permission_overrides_for

    AdminUser.objects.create(
        user_id="333",
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users"],  # no wallet
        permission_overrides=permission_overrides_for(["users"]),
        is_active=True,
    )
    identity = AdminAuth.resolve(user_id="333", platform=PLATFORM)
    with pytest.raises(AuthorizationError):
        AdminService.adjust_balance(actor=identity, user_id=TARGET, amount=1, reason="x")


def test_balance_adjustment_requires_reason(owner_identity, target_user) -> None:
    with pytest.raises(AdminError):
        AdminService.adjust_balance(actor=owner_identity, user_id=TARGET, amount=1, reason="")


def test_balance_adjustment_refuses_zero(owner_identity, target_user) -> None:
    with pytest.raises(AdminError):
        AdminService.adjust_balance(actor=owner_identity, user_id=TARGET, amount=0, reason="x")


def test_balance_adjustment_writes_audit(admin_identity, target_user) -> None:
    from apps.adminpanel.models import AdminAuditLog

    AdminService.adjust_balance(actor=admin_identity, user_id=TARGET, amount=25000, reason="هدیه")
    row = AdminAuditLog.objects.filter(action="wallet_adjusted", target_id=TARGET).first()
    assert row is not None
    assert row.admin_id == SUB_ADMIN
    assert row.detail["amount"] == 25000


def test_negative_adjustment_cannot_go_below_zero(admin_identity, target_user) -> None:
    with pytest.raises(AdminError):
        AdminService.adjust_balance(
            actor=admin_identity, user_id=TARGET, amount=-100, reason="جریمه"
        )


# --- ban / special ----------------------------------------------------------


def test_admin_can_ban_and_unban(admin_identity, target_user) -> None:
    AdminService.set_ban(actor=admin_identity, user_id=TARGET, banned=True, reason="اسپم")
    target_user.refresh_from_db()
    assert target_user.is_banned is True

    AdminService.set_ban(actor=admin_identity, user_id=TARGET, banned=False, reason="رفع")
    target_user.refresh_from_db()
    assert target_user.is_banned is False


def test_ban_requires_reason(admin_identity, target_user) -> None:
    with pytest.raises(AdminError):
        AdminService.set_ban(actor=admin_identity, user_id=TARGET, banned=True, reason="")


def test_admin_can_grant_special(admin_identity, target_user, free_plan) -> None:
    AdminService.set_special(actor=admin_identity, user_id=TARGET, special=True, reason="ویژه")
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.role == "premium"
    # Granting the free subscription must NOT set the admin-managed
    # Special User designation flag (they are independent entitlements).
    assert identity.is_special is False


def test_special_does_not_grant_admin_powers(admin_identity, target_user, free_plan) -> None:
    """Granting special must never make the user staff or authorized."""
    AdminService.set_special(actor=admin_identity, user_id=TARGET, special=True, reason="ویژه")
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_staff is False
    assert not identity.can("users.view")


def test_special_designation_is_independent_grant_and_revoke(
    admin_identity, target_user
) -> None:
    """The admin-managed designation resolves without any subscription."""
    AdminService.set_special_designation(
        actor=admin_identity, user_id=TARGET, special=True, reason="ویژه"
    )
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_special is True
    assert identity.role == "premium"
    # Designation alone grants no admin powers, no AI access and no plan.
    assert identity.is_staff is False
    assert not identity.can("users.view")
    assert identity.is_special_ai_enabled is False

    from apps.subscriptions.services import SubscriptionService

    assert SubscriptionService.current(user_id=TARGET, platform=PLATFORM) is None

    AdminService.set_special_designation(
        actor=admin_identity, user_id=TARGET, special=False, reason="لغو"
    )
    revoked = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert revoked.is_special is False
    assert revoked.role == "free"


# --- statistics -------------------------------------------------------------


def test_stats_report_real_counts(target_user) -> None:
    stats = AdminService.stats(platform=PLATFORM)
    assert stats.total_users >= 1
    assert stats.premium >= 0
    assert stats.revenue >= 0
    assert stats.balance_total >= 0


def test_stats_count_perpetual_subscriptions_as_premium() -> None:
    """``expires_at = NULL`` never expires — the dashboard must count it."""
    from apps.subscriptions.models import Plan, Subscription
    from apps.subscriptions.services import SubscriptionService

    plan = Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
    SubscriptionService.activate(user_id="31", plan=plan, platform=PLATFORM)  # expires
    Subscription.objects.create(
        platform=PLATFORM, user_id="32", plan=plan, is_active=True, expires_at=None
    )

    assert AdminService.stats(platform=PLATFORM).premium == 2


# --- Special AI and File Access Controls -------------------------------------


def test_set_special_ai_grants_and_revokes_independently(
    admin_identity, target_user
) -> None:
    """Special AI access is independent of designation and file access."""
    AdminService.set_special_designation(
        actor=admin_identity, user_id=TARGET, special=True, reason="ویژه"
    )
    AdminService.set_special_ai(
        actor=admin_identity,
        user_id=TARGET,
        enabled=True,
        allowance=100000,
        expires_in_days=30,
        reason="AI access",
    )
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_special is True
    assert identity.is_special_ai_enabled is True
    assert identity.special_ai_allowance == 100000
    assert identity.special_ai_expires_at is not None

    # Revoking AI does not affect designation
    AdminService.set_special_ai(
        actor=admin_identity,
        user_id=TARGET,
        enabled=False,
        allowance=0,
        expires_in_days=None,
        reason="Revoke AI",
    )
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_special is True
    assert identity.is_special_ai_enabled is False
    assert identity.special_ai_allowance == 0


def test_set_special_file_access_grants_and_revokes_independently(
    admin_identity, target_user
) -> None:
    """Elevated file access is independent of designation and AI access."""
    AdminService.set_special_designation(
        actor=admin_identity, user_id=TARGET, special=True, reason="ویژه"
    )
    AdminService.set_special_file_access(
        actor=admin_identity,
        user_id=TARGET,
        enabled=True,
        expires_in_days=30,
        reason="File access",
    )
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_special is True
    assert identity.special_file_expires_at is not None

    # Revoking file access does not affect designation
    AdminService.set_special_file_access(
        actor=admin_identity,
        user_id=TARGET,
        enabled=False,
        expires_in_days=None,
        reason="Revoke file",
    )
    identity = AdminAuth.resolve(user_id=TARGET, platform=PLATFORM)
    assert identity.is_special is True
    assert identity.special_file_expires_at is None


def test_set_special_ai_requires_authorization(target_user) -> None:
    """Unauthorized users cannot grant Special AI access."""
    from apps.adminpanel.auth import Identity

    unauthorized = Identity(
        user_id="999999",
        platform=PLATFORM,
        role="free",
        is_special=False,
        is_special_ai_enabled=False,
        special_ai_allowance=0,
        special_ai_expires_at=None,
        special_file_expires_at=None,
        special_expires_at=None,
        permissions=frozenset(),
        is_owner=False,
        is_admin=False,
    )
    with pytest.raises(AuthorizationError):
        AdminService.set_special_ai(
            actor=unauthorized,
            user_id=TARGET,
            enabled=True,
            allowance=100000,
            expires_in_days=30,
            reason="Unauthorized",
        )


def test_set_special_file_access_requires_authorization(target_user) -> None:
    """Unauthorized users cannot grant elevated file access."""
    from apps.adminpanel.auth import Identity

    unauthorized = Identity(
        user_id="999999",
        platform=PLATFORM,
        role="free",
        is_special=False,
        is_special_ai_enabled=False,
        special_ai_allowance=0,
        special_ai_expires_at=None,
        special_file_expires_at=None,
        special_expires_at=None,
        permissions=frozenset(),
        is_owner=False,
        is_admin=False,
    )
    with pytest.raises(AuthorizationError):
        AdminService.set_special_file_access(
            actor=unauthorized,
            user_id=TARGET,
            enabled=True,
            expires_in_days=30,
            reason="Unauthorized",
        )


def test_set_special_ai_validates_allowance(admin_identity, target_user) -> None:
    """Negative allowance is rejected."""
    with pytest.raises(AdminError, match="معاونت هوش مصنوعی نمی‌تواند منفی باشد"):
        AdminService.set_special_ai(
            actor=admin_identity,
            user_id=TARGET,
            enabled=True,
            allowance=-1,
            expires_in_days=30,
            reason="Invalid",
        )


def test_set_special_ai_validates_reason(admin_identity, target_user) -> None:
    """Empty reason is rejected."""
    with pytest.raises(AdminError):
        AdminService.set_special_ai(
            actor=admin_identity,
            user_id=TARGET,
            enabled=True,
            allowance=100000,
            expires_in_days=30,
            reason="",
        )


def test_set_special_file_access_validates_reason(admin_identity, target_user) -> None:
    """Empty reason is rejected."""
    with pytest.raises(AdminError):
        AdminService.set_special_file_access(
            actor=admin_identity,
            user_id=TARGET,
            enabled=True,
            expires_in_days=30,
            reason="",
        )

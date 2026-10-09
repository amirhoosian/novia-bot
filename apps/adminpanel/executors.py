"""Executors for the queued critical actions.

Each function receives the approved :class:`~apps.adminpanel.models.PendingApproval`
and performs the actual change. They are only ever called after the main admin
presses ``[✅ تایید]``.
"""

from __future__ import annotations

import logging

from .models import CriticalAction, PendingApproval

logger = logging.getLogger(__name__)


def _wallet_edit(approval: PendingApproval) -> str:
    """Adjust a user's wallet balance."""
    from apps.wallet.services import WalletService

    data = approval.payload
    txn = WalletService.adjust(
        user_id=str(data["user_id"]),
        amount=data["amount"],
        description=data.get("description", "اصلاح توسط مدیر اصلی"),
        performed_by=approval.decided_by or "main",
        platform=approval.platform,
    )
    return f"موجودی {data['user_id']} به {txn.balance_after:,} رسید."


def _delete_user(approval: PendingApproval) -> str:
    """Delete a user's wallet, transactions and subscription."""
    from apps.payments.models import Payment
    from apps.subscriptions.models import Subscription
    from apps.wallet.models import Wallet

    user_id = str(approval.payload["user_id"])
    # Scoped to the approval's platform: deleting on one platform must never
    # wipe the same id's rows on another.
    platform = approval.platform
    counts = {
        "wallet": Wallet.objects.filter(user_id=user_id, platform=platform).delete()[0],
        "payments": Payment.objects.filter(user_id=user_id, platform=platform).delete()[0],
        "subscription": Subscription.objects.filter(user_id=user_id, platform=platform).delete()[0],
    }
    return f"اطلاعات کاربر {user_id} حذف شد: {counts}"


def _toggle_subscription(approval: PendingApproval) -> str:
    """Toggle a user's subscription, or grant one when the request says so.

    ``/admin_grant`` queues the same critical action as
    ``/admin_toggle_subscription``; the ``grant`` flag in the payload is what
    tells the executor apart, so an approved grant really activates a plan
    instead of flipping (and failing on) a subscription the user has none of.
    """
    from apps.subscriptions.services import SubscriptionError, SubscriptionService

    data = approval.payload
    user_id = str(data["user_id"])
    platform = approval.platform
    try:
        if data.get("grant"):
            plan_code = str(data.get("plan_code") or "")
            if plan_code:
                plan = SubscriptionService.get_plan(plan_code)
                if plan is None:
                    return f"❌ پلن «{plan_code}» پیدا نشد."
                subscription = SubscriptionService.activate(
                    user_id=user_id, plan=plan, platform=platform, source="admin"
                )
            else:
                subscription = SubscriptionService.grant_free(user_id=user_id, platform=platform)
            title = subscription.plan.title if subscription.plan else "—"
            return f"✅ اشتراک {user_id} فعال شد ({title})."
        state = SubscriptionService.toggle(user_id=user_id, platform=platform)
    except SubscriptionError as exc:
        return f"❌ {exc}"
    if state is None:
        return f"کاربر {user_id} اشتراکی ندارد."
    return f"اشتراک {user_id} {'فعال' if state else 'غیرفعال'} شد."


def _plan_create(approval: PendingApproval) -> str:
    """Create a plan requested by a sub-admin."""
    from apps.subscriptions.services import SubscriptionService

    data = approval.payload
    plan = SubscriptionService.create_plan(
        code=data["code"],
        title=data["title"],
        price=int(data["price"]),
        duration_days=int(data["duration_days"]),
        description=data.get("description", ""),
    )
    return f"پلن «{plan.title}» ساخته شد (کد: {plan.code})."


def _plan_edit(approval: PendingApproval) -> str:
    """Update a plan requested by a sub-admin."""
    from apps.subscriptions.services import SubscriptionService

    data = approval.payload
    plan = SubscriptionService.get_plan(data["code"])
    if plan is None:
        return "پلن پیدا نشد."
    for field in ("title", "price", "duration_days", "description"):
        if field in data:
            setattr(plan, field, data[field])
    plan.full_clean(exclude=["code"])
    plan.save()
    return f"پلن «{plan.title}» به‌روزرسانی شد."


def _plan_delete(approval: PendingApproval) -> str:
    """Delete a plan requested by a sub-admin."""
    from apps.subscriptions.models import Plan

    plan = Plan.objects.filter(code=approval.payload["code"]).first()
    if plan is None:
        return "پلن پیدا نشد."
    if plan.subscriptions.exists():
        return "این پلن برای کاربران فعال شده و حذف نمی‌شود."
    title = plan.title
    plan.delete()
    return f"پلن «{title}» حذف شد."


def _admin_add(approval: PendingApproval) -> str:
    """Add a sub-admin requested by another sub-admin."""
    from .services import AdminError, AdminService

    data = approval.payload
    try:
        AdminService.add_sub_admin(
            user_id=str(data["user_id"]),
            added_by=approval.decided_by or "main",
            permissions=data.get("permissions", ""),
            platform=approval.platform,
        )
    except AdminError as exc:
        return str(exc)
    return f"مدیر {data['user_id']} اضافه شد."


def _admin_remove(approval: PendingApproval) -> str:
    """Remove a sub-admin requested by another sub-admin."""
    from .services import AdminError, AdminService

    try:
        AdminService.remove_admin(
            user_id=str(approval.payload["user_id"]), platform=approval.platform
        )
    except AdminError as exc:
        return str(exc)
    return f"مدیر {approval.payload['user_id']} حذف شد."


def _admin_perms(approval: PendingApproval) -> str:
    """Change a sub-admin's permissions."""
    from .services import AdminError, AdminService

    data = approval.payload
    try:
        perms = AdminService.set_permissions(
            user_id=str(data["user_id"]),
            permissions=data.get("permissions", ""),
            platform=approval.platform,
        )
    except AdminError as exc:
        return str(exc)
    return f"دسترسی‌های {data['user_id']}: {', '.join(perms) or 'هیچ'}"


#: action value -> executor
EXECUTORS = {
    CriticalAction.WALLET_EDIT.value: _wallet_edit,
    CriticalAction.DELETE_USER.value: _delete_user,
    CriticalAction.TOGGLE_SUBSCRIPTION.value: _toggle_subscription,
    CriticalAction.PLAN_CREATE.value: _plan_create,
    CriticalAction.PLAN_EDIT.value: _plan_edit,
    CriticalAction.PLAN_DELETE.value: _plan_delete,
    CriticalAction.ADMIN_ADD.value: _admin_add,
    CriticalAction.ADMIN_REMOVE.value: _admin_remove,
    CriticalAction.ADMIN_PERMS.value: _admin_perms,
}


def get_executor(action: str):
    """Return the executor for a critical action.

    Args:
        action: The :class:`CriticalAction` value.

    Returns:
        The executor callable, or ``None`` when the action has no executor.
    """
    return EXECUTORS.get(action)

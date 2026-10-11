"""Admin restrictions with a mandatory reason, an audit trail and an alert.

Every punitive action an admin can take on a user follows the same contract:

1. the reason is **mandatory** — an unexplained ban is not an audit trail;
2. the action is written to :class:`~apps.adminpanel.models.AdminAuditLog`;
3. the owner receives an instant Telegram alert naming the admin, the kind of
   restriction, the target and the reason.

Nothing here decides *whether* the caller is allowed to act (that is
:mod:`apps.adminpanel.rbac` plus the command-level permission guard) — this
module performs, records and reports.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from apps.core.permissions import main_admin_id

logger = logging.getLogger(__name__)


class RestrictionError(Exception):
    """Raised when a restriction cannot be applied as asked."""


class RestrictionKind:
    """The kinds of restriction the bot knows how to record."""

    BAN = "ban"
    RESTRICT = "restrict"
    FINE = "fine"
    UNBAN = "unban"

    ALL = (BAN, RESTRICT, FINE, UNBAN)

    #: Restriction id → Persian label (used in confirmations and alerts).
    #: ``manual_adjust`` is not a :data:`ALL` restriction — it is the audit id
    #: a direct ``/admin_wallet`` top-up uses — but it is reported the same way.
    LABELS = {
        BAN: "مسدودسازی",
        RESTRICT: "محدودسازی",
        FINE: "جریمه مالی",
        UNBAN: "رفع مسدودی",
        "manual_adjust": "تغییر دستی موجودی کیف پول",
    }


#: Admin action id → Persian label used in owner alerts.
#: Unknown ids fall back to the raw id so nothing is ever hidden from the owner.
ACTION_LABELS: dict[str, str] = {
    "wallet_adjusted": "تغییر موجودی کیف پول",
    "balance_adj": "تغییر موجودی کیف پول",
    "user_banned": "مسدودسازی کاربر",
    "user_unbanned": "رفع مسدودی کاربر",
    "special_granted": "اعطای وضعیت ویژه",
    "special_revoked": "لغو وضعیت ویژه",
    "special_designation_granted": "اعطای 임명 especial کاربری",
    "special_designation_revoked": "لغو 임명 especial کاربری",
    "special_designation_extended": "تمدین 임명 especial کاربری",
    "special_ai_granted": "اعطای دسترسی هوش مصنوعی especial",
    "special_ai_revoked": "لغو دسترسی هوش مصنوعی especial",
    "special_ai_extended": "تمدین دسترسی هوش مصنوعی especial",
    "special_file_granted": "اعطای دسترسی فایل ارتقایی especial",
    "special_file_revoked": "لغو دسترسی فایل ارتقایی especial",
    "gift_plan": "هدیه اشتراک",
    "subscription_toggle": "تغییر وضعیت اشتراک",
    "subscription_granted": "اعطای اشتراک",
    "sales_closed": "بستن فروش",
    "sales_opened": "باز کردن فروش",
    "maintenance_on": "فعال‌سازی حالت تعمیر",
    "maintenance_off": "خروج از حالت تعمیر",
    "plan_create": "ایجاد پلن",
    "plan_update": "ویرایش پلن",
    "plan_state": "تغییر وضعیت پلن",
    "plan_delete": "حذف پلن",
    "coupon_create": "ایجاد کد تخفیف",
    "coupon_state": "تغییر وضعیت کد تخفیف",
    "discount_create": "ایجاد تخفیف",
    "admin_added": "افزودن ادمین",
    "admin_removed": "حذف ادمین",
    "admin_perms": "تغییر دسترسی ادمین",
    "user_deleted": "حذف کاربر",
    "gateway_cfg": "تغییر درگاه پرداخت",
    "card_update": "تغییر کارت مقصد پرداخت",
    "limits_cfg": "تغییر محدودیت‌های پرداخت",
    "settings_changed": "تغییر پیکربندی ربات",
}


def require_reason(reason: str) -> str:
    """Validate the mandatory reason/title of a restriction.

    Args:
        reason: Raw text from the admin command.

    Returns:
        The stripped reason (at least 3 characters).

    Raises:
        RestrictionError: When the reason is missing or too short to be useful.
    """
    text = " ".join(str(reason or "").split())
    if len(text) < 3:
        raise RestrictionError(
            "عنوان/دلیل اجباری است؛ بدون دلیل، محدودیتی اعمال نمی‌شود.\n"
            "مثال: /admin_ban 123 تقلب در پرداخت"
        )
    return text


def admin_display_name(admin_id: str, platform: str) -> str:
    """Return a human label for an admin (profile name, falling back to id).

    Args:
        admin_id: Admin platform id.
        platform: Platform name.

    Returns:
        ``"First Last"`` / ``@username`` when the profile exists, else the id.
    """
    from apps.users.models import UserProfile

    profile = UserProfile.objects.filter(platform=platform, user_id=str(admin_id)).first()
    if profile is None:
        return str(admin_id)
    return profile.display_name


def alert_text(*, admin_name: str, kind: str, target: str, reason: str) -> str:
    """Build the instant alert sent to the owner.

    Args:
        admin_name: Who applied the restriction.
        kind: Restriction id (``ban`` …).
        target: Restricted user id.
        reason: The mandatory reason.

    Returns:
        The exact alert line the product owner asked for.
    """
    label = RestrictionKind.LABELS.get(kind, kind)
    return (
        f"Alert: Admin {admin_name} applied restriction {label} "
        f"on User {target}. Reason: {reason}"
    )


def audit(
    *,
    admin_id: str,
    platform: str,
    action: str,
    target_id: str,
    reason: str,
    detail: dict | None = None,
    notify: bool = False,
):
    """Record one restriction in the audit log.

    Args:
        admin_id: Admin who acted.
        platform: Platform name.
        action: One of :class:`RestrictionKind`.
        target_id: Target user id.
        reason: Mandatory reason.
        detail: Extra context (amount, previous state …).
        notify: Alert the owner once the row is written (never raises).

    Returns:
        The created :class:`~apps.adminpanel.models.AdminAuditLog` row.
    """
    from .models import AdminAuditLog

    row = AdminAuditLog.objects.create(
        admin_id=str(admin_id),
        platform=platform,
        action=action,
        target_id=str(target_id),
        reason=reason[:255],
        detail=detail or {},
    )
    if notify:
        notify_owner_text(
            platform,
            action_alert(
                admin_name=admin_display_name(str(admin_id), platform),
                admin_id=str(admin_id),
                action=action,
                target_id=str(target_id),
                reason=reason,
                detail=detail,
            ),
        )
    return row


def notify_owner(platform: str, *, admin_name: str, kind: str, target: str, reason: str) -> bool:
    """Send the instant alert to the SuperAdmin (never raises).

    Args:
        platform: Platform to send on.
        admin_name: Who applied the restriction.
        kind: Restriction id.
        target: Restricted user id.
        reason: Mandatory reason.

    Returns:
        ``True`` when the message left the process.
    """
    try:
        text = alert_text(admin_name=admin_name, kind=kind, target=target, reason=reason)
    except Exception:  # pragma: no cover - never raises by contract
        logger.exception("Restriction alert could not be built (%s)", kind)
        return False
    return notify_owner_text(platform, text)


def notify_owner_text(platform: str, text: str) -> bool:
    """Send one pre-built alert to the SuperAdmin (never raises).

    Args:
        platform: Platform to send on.
        text: Ready-to-send message.

    Returns:
        ``True`` when the message left the process.
    """
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).send_message(str(main_admin_id(platform)), text)
        return True
    except Exception:  # an alert failure must never break the mutation
        logger.exception("Owner alert could not be sent on %s", platform)
        return False


def action_alert(
    *,
    admin_name: str,
    admin_id: str,
    action: str,
    target_id: str,
    reason: str,
    detail: dict | None = None,
) -> str:
    """Build the owner alert for a completed administrative action.

    Args:
        admin_name: Human label for the acting admin.
        admin_id: Acting admin id.
        action: Action id (see :data:`ACTION_LABELS`).
        target_id: Affected user/row id.
        reason: The reason the admin gave.
        detail: Optional before/after metadata.

    Returns:
        A ready-to-send multi-line message.
    """
    import json

    lines = [
        "🔔 اقدام مدیر ثبت شد",
        f"ادمین: {admin_name} ({admin_id})",
        f"عملیات: {ACTION_LABELS.get(action, action)}",
        f"هدف: {target_id}",
        f"دلیل: {reason or '—'}",
    ]
    if detail:
        payload = json.dumps(detail, ensure_ascii=False, default=str)
        lines.append(f"جزئیات: {payload[:200]}")
    stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
    lines.append(f"زمان: {stamp}")
    return "\n".join(lines)


def record_action(
    *,
    admin_id: str,
    platform: str,
    action: str,
    target_id: str,
    reason: str = "",
    detail: dict | None = None,
    notify: bool = True,
) -> None:
    """Record one completed admin action and alert the owner.

    This is the single choke point every administrative mutation uses: one
    :class:`~apps.adminpanel.models.AdminAuditLog` writer and one owner
    notification path, neither of which may break the mutation it describes.

    Args:
        admin_id: Acting admin id.
        platform: Platform name.
        action: Action id.
        target_id: Affected user/row id.
        reason: Reason given by the admin.
        detail: Optional before/after metadata.
        notify: Whether the owner must be alerted.
    """
    try:
        audit(
            admin_id=admin_id,
            platform=platform,
            action=action,
            target_id=str(target_id),
            reason=reason,
            detail=detail or {},
            notify=notify,
        )
    except Exception:  # pragma: no cover - audit must not lose the mutation
        logger.exception("Audit write failed for %s on %s", action, target_id)


def _set_banned(platform: str, target: str, banned: bool, reason: str) -> dict:
    """Flip ``UserProfile.is_banned`` (creating the row when missing)."""
    from apps.users.models import UserProfile

    profile, _created = UserProfile.objects.get_or_create(platform=platform, user_id=str(target))
    previous = bool(profile.is_banned)
    profile.is_banned = banned
    profile.ban_reason = reason if banned else ""
    profile.save(update_fields=["is_banned", "ban_reason"])
    return {"previous_banned": previous, "is_banned": banned}


def _set_restricted(platform: str, target: str, restricted: bool, reason: str) -> dict:
    """Strip paid status (never an admin/owner) and remember why."""
    from apps.users.models import UserProfile, UserRole

    profile, _created = UserProfile.objects.get_or_create(platform=platform, user_id=str(target))
    previous_role = profile.role
    previous_premium = bool(profile.is_premium)
    if restricted:
        # An admin is never demoted by this tool: that is a role change, and
        # role changes are owner-only (see apps.adminpanel.rbac).
        profile.is_premium = False
        fields = ["is_premium"]
        if profile.role == str(UserRole.PREMIUM):
            profile.role = str(UserRole.FREE)
            fields.append("role")
        profile.save(update_fields=fields)
        return {
            "previous_role": previous_role,
            "previous_premium": previous_premium,
            "restricted": True,
            "reason": reason,
        }
    # Unrestricting restores nothing automatically: the owner decides the new
    # state; this only clears the "restricted" marker recorded at apply time.
    return {"previous_role": previous_role, "restricted": False, "reason": reason}


def apply_restriction(
    *,
    platform: str,
    admin_id: str,
    target: str,
    kind: str,
    reason: str,
    amount: int = 0,
) -> tuple[dict, str]:
    """Apply, record and report one restriction.

    Args:
        platform: Platform name.
        admin_id: Admin performing the action.
        target: Target user id.
        kind: One of :class:`RestrictionKind`.
        reason: Mandatory reason (validated here, not by the caller).
        amount: Positive amount for a :data:`RestrictionKind.FINE`.

    Returns:
        ``(detail, confirmation_message)``.

    Raises:
        RestrictionError: For an unknown kind, a missing reason, a bad amount
            or an insufficient balance while fining.
    """
    if kind not in RestrictionKind.ALL:
        raise RestrictionError("نوع محدودیت نامعتبر است.")
    clean_reason = require_reason(reason)
    target = str(target)

    detail: dict
    if kind == RestrictionKind.BAN:
        detail = _set_banned(platform, target, True, clean_reason)
    elif kind == RestrictionKind.UNBAN:
        detail = _set_banned(platform, target, False, clean_reason)
    elif kind == RestrictionKind.RESTRICT:
        detail = _set_restricted(platform, target, True, clean_reason)
    else:  # fine
        if amount <= 0:
            raise RestrictionError("مبلغ جریمه باید بزرگ‌تر از صفر باشد.")
        from apps.wallet.services import WalletError, WalletService

        try:
            txn = WalletService.withdraw(
                user_id=target,
                platform=platform,
                amount=amount,
                description=f"جریمه: {clean_reason}"[:255],
                performed_by=admin_id,
            )
        except WalletError as exc:
            raise RestrictionError(str(exc)) from exc
        detail = {"amount": amount, "balance_after": txn.balance_after}

    audit(
        admin_id=admin_id,
        platform=platform,
        action=kind,
        target_id=target,
        reason=clean_reason,
        detail=detail,
    )
    admin_name = admin_display_name(admin_id, platform)
    notify_owner(platform, admin_name=admin_name, kind=kind, target=target, reason=clean_reason)

    label = RestrictionKind.LABELS.get(kind, kind)
    message = f"✅ {label} روی کاربر {target} اعمال شد.\n📌 دلیل: {clean_reason}"
    if kind == RestrictionKind.FINE:
        message += f"\n💰 مبلغ: {amount:,} ریال"
    return detail, message


def recent(limit: int = 15) -> list:
    """Return the newest audit rows (used by the admin panel).

    Args:
        limit: Maximum number of rows.

    Returns:
        A list of :class:`~apps.adminpanel.models.AdminAuditLog`.
    """
    from .models import AdminAuditLog

    return list(AdminAuditLog.objects.order_by("-created_at", "-id")[:limit])


def audit_lines(limit: int = 10) -> str:
    """Render the newest restrictions as a Persian report.

    Args:
        limit: Maximum number of rows.

    Returns:
        A ready-to-send message (explains when there is nothing to show).
    """
    rows = recent(limit)
    if not rows:
        return "📜 هیچ محدودیتی ثبت نشده است."
    lines = ["📜 آخرین محدودیت‌های اعمال‌شده:", ""]
    for row in rows:
        stamp = timezone.localtime(row.created_at).strftime("%Y-%m-%d %H:%M")
        lines.append(
            f"• {RestrictionKind.LABELS.get(row.action, row.action)} "
            f"روی {row.target_id} — {row.reason} ({row.admin_id}، {stamp})"
        )
    return "\n".join(lines)


__all__ = [
    "ACTION_LABELS",
    "RestrictionError",
    "RestrictionKind",
    "action_alert",
    "admin_display_name",
    "alert_text",
    "apply_restriction",
    "audit",
    "audit_lines",
    "notify_owner",
    "notify_owner_text",
    "recent",
    "record_action",
    "require_reason",
]

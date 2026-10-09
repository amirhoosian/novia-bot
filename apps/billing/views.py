"""``/api/v1/admin/`` — the SuperAdmin JSON API of the commercial panel.

Every endpoint here sits behind :func:`apps.adminpanel.webapi.superadmin_required`,
so a sub-admin gets a flat ``403`` before any handler code runs (pricing,
gateway and role surfaces may never be widened by a permission list), and a
stamped signature is still required for everyone.

Views stay thin: authenticate → parse → one service call → map
``BillingError``/``CrmError``/``ConfigError`` to ``400``. Every mutation
reaches the database with a **mandatory ``reason``**, which the services
write into the immutable audit log.
"""

from __future__ import annotations

from datetime import datetime
from datetime import time as dt_time

from django.utils import dateparse, timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.webapi import superadmin_required
from apps.billing.services import (
    PLAN_EDITABLE,
    BillingError,
    CouponService,
    PlanService,
)

PLATFORM = "telegram"


def _bad(error: str) -> Response:
    """Return the shared ``400`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _ok(**payload) -> Response:
    """Return the shared ``200`` body."""
    return Response({"ok": True, **payload})


def _reason(body) -> str:
    """Extract the mandatory audit reason from a payload."""
    return str((body or {}).get("reason", ""))


def _reason_or_owner(body, caller: str):
    """Resolve the audit reason; the owner may omit it (still audited)."""
    from apps.core.permissions import is_main_admin

    text = str((body or {}).get("reason", "") or "").strip()
    if text:
        return text[:255]
    if is_main_admin(str(caller)):
        return "—"
    return _bad("دلیل عملیات الزامی است.")


def _parse_expiry(value):
    """Parse a coupon expiry sent as ISO date or datetime.

    Args:
        value: ``""``/``None`` (no expiry), an ISO date or an ISO datetime.

    Returns:
        An aware datetime, or ``None``.

    Raises:
        BillingError: When the text cannot be parsed.
    """
    text = str(value or "").strip()
    if not text:
        return None
    moment = dateparse.parse_datetime(text)
    if moment is None:
        day = dateparse.parse_date(text)
        if day is None:
            raise BillingError("تاریخ انقضا نامعتبر است (مثال: 2026-12-31).")
        moment = timezone.make_aware(datetime.combine(day, dt_time.min))
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment)
    return moment


# --- plans -----------------------------------------------------------------


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_plans(request, caller):
    """List every plan (GET) or create one (POST, reason required)."""
    if request.method == "GET":
        include_archived = str(request.query_params.get("archived", "1")) != "0"
        return _ok(plans=PlanService.list(include_archived=include_archived))

    body = request.data or {}
    try:
        plan = PlanService.create(
            code=str(body.get("code", "")),
            title=str(body.get("title", "")),
            price=body.get("price", 0),
            duration_days=body.get("duration_days", 30),
            description=str(body.get("description", "")),
            sort_order=body.get("sort_order", 0),
            quotas=body.get("quotas"),
            features=body.get("features"),
            actor=caller,
            reason=_reason(body),
        )
    except BillingError as exc:
        return _bad(str(exc))
    return _ok(plan=PlanService.as_dict(plan))


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_plan_update(request, caller):
    """Edit plan fields (price, duration, quotas, features); reason required."""
    body = request.data or {}
    try:
        plan_id = int(body.get("id", 0))
    except (TypeError, ValueError):
        return _bad("شناسه پلن نامعتبر است.")
    fields = {key: body[key] for key in PLAN_EDITABLE if key in body}
    try:
        plan = PlanService.update(plan_id, fields, actor=caller, reason=_reason(body))
    except BillingError as exc:
        return _bad(str(exc))
    return _ok(plan=PlanService.as_dict(plan))


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_plan_state(request, caller):
    """Activate or archive a plan; reason required."""
    body = request.data or {}
    try:
        plan_id = int(body.get("id", 0))
    except (TypeError, ValueError):
        return _bad("شناسه پلن نامعتبر است.")
    try:
        plan = PlanService.set_active(
            plan_id,
            active=bool(body.get("active")),
            actor=caller,
            reason=_reason(body),
        )
    except BillingError as exc:
        return _bad(str(exc))
    return _ok(plan=PlanService.as_dict(plan))


# --- coupons ---------------------------------------------------------------


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_coupons(request, caller):
    """List every coupon (GET) or create one (POST, reason required)."""
    if request.method == "GET":
        return _ok(coupons=CouponService.list_all())

    body = request.data or {}
    max_uses = body.get("max_uses")
    if max_uses in ("", None):
        max_uses = None
    try:
        coupon = CouponService.create(
            code=str(body.get("code", "")),
            value=body.get("value", 0),
            kind=str(body.get("kind", "percent")),
            title=str(body.get("title", "")),
            min_amount=body.get("min_amount", 0),
            first_time_only=bool(body.get("first_time_only")),
            max_uses=max_uses,
            expires_at=_parse_expiry(body.get("expires_at")),
            actor=caller,
            reason=_reason(body),
        )
    except BillingError as exc:
        return _bad(str(exc))
    return _ok(coupon=CouponService.as_dict(coupon), created_id=coupon.pk)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_coupon_state(request, caller):
    """Activate or deactivate a coupon; reason required."""
    body = request.data or {}
    try:
        coupon_id = int(body.get("id", 0))
    except (TypeError, ValueError):
        return _bad("شناسه کد تخفیف نامعتبر است.")
    try:
        CouponService.set_active(
            coupon_id, active=bool(body.get("active")), actor=caller, reason=_reason(body)
        )
    except BillingError as exc:
        return _bad(str(exc))
    return _ok(coupons=CouponService.list_all())


# --- user CRM --------------------------------------------------------------


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_user_search(request, caller):
    """Inspect one customer by Telegram id or @username."""
    from apps.adminpanel.crm import CrmError, user_profile

    query = str((request.data or {}).get("query", "")).strip()
    if not query:
        return _bad("شناسه یا نام کاربری را وارد کنید.")
    try:
        profile = user_profile(query=query, platform=PLATFORM)
    except CrmError as exc:
        return _bad(str(exc))
    return _ok(profile=profile)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_user_balance(request, caller):
    """Apply a manual wallet adjustment (signed, never below zero)."""
    from apps.adminpanel.crm import CrmError, adjust_balance

    body = request.data or {}
    try:
        result = adjust_balance(
            admin_id=caller,
            user_id=str(body.get("user_id", "")),
            amount=body.get("amount", 0),
            reason=_reason(body),
            platform=PLATFORM,
        )
    except CrmError as exc:
        return _bad(str(exc))
    return _ok(**result)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_user_gift(request, caller):
    """Grant a gift subscription (plan duration applies, reason required)."""
    from apps.adminpanel.crm import CrmError, gift_plan

    body = request.data or {}
    try:
        result = gift_plan(
            admin_id=caller,
            user_id=str(body.get("user_id", "")),
            plan_code=str(body.get("plan_code", "")),
            reason=_reason(body),
            platform=PLATFORM,
        )
    except CrmError as exc:
        return _bad(str(exc))
    return _ok(**result)


# --- live system configuration --------------------------------------------


def _gateway_payload() -> dict:
    """Return the gateway config for the panel — secrets masked, never raw."""
    from apps.core import system_config
    from apps.payments import gateways

    settings = system_config.gateway_settings()
    return {
        "gateway": settings["gateway"],
        "effective_gateway": gateways.configured_gateway_name(),
        "merchant_id_masked": system_config.mask_secret(str(settings["merchant_id"])),
        "has_merchant_id": bool(str(settings["merchant_id"]).strip()),
        "api_key_masked": system_config.mask_secret(str(settings["api_key"])),
        "has_api_key": bool(str(settings["api_key"]).strip()),
        "sandbox": bool(settings["sandbox"]),
        "choices": [
            {"value": "", "label": "فقط کارت به کارت"},
            {"value": "zarinpal", "label": "زرین‌پال"},
            {"value": "idpay", "label": "آیدی‌پی"},
        ],
    }


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_config(request, caller):
    """Gateway credentials (masked), service limits, cards and switches."""
    from apps.core import bot_settings, system_config
    from apps.payments.models import CardInfo
    from config.feature_flags import FEATURE_FLAGS

    cards = [
        {
            "id": card.pk,
            "number": card.card_number,
            "holder": card.card_holder,
            "bank": card.bank_name,
            "is_active": bool(card.is_active),
            "daily_limit": int(card.daily_limit or 0),
            "updated_by": card.updated_by,
        }
        for card in CardInfo.objects.all().order_by("-is_active", "-updated_at")
    ]
    # The log-channel section rides along so the config tab renders in one
    # request; it is absent while the LOGS flag is off.
    log_channel: dict = {}
    if FEATURE_FLAGS["LOGS"]:
        from apps.logs import channel

        log_channel = channel.settings()
    return _ok(
        gateway=_gateway_payload(),
        limits=system_config.service_limits(),
        limit_bounds=system_config.LIMIT_BOUNDS,
        switches=bot_settings.snapshot(),
        cards=cards,
        log_channel=log_channel,
    )


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_config_gateway(request, caller):
    """Switch the payment gateway / rotate credentials without a restart."""
    from apps.core import system_config
    from apps.core.system_config import ConfigError

    body = request.data or {}
    reason = _reason_or_owner(body, caller)
    if not isinstance(reason, str):
        return reason
    values = {
        key: body[key] for key in ("gateway", "merchant_id", "api_key", "sandbox") if key in body
    }
    if not values:
        return _bad("تنظیمی ارسال نشده است.")
    try:
        system_config.set_gateway(values, updated_by=caller)
    except ConfigError as exc:
        return _bad(str(exc))
    from apps.adminpanel.restrictions import audit

    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="gateway_cfg",
        target_id="payment_gateway",
        reason=reason[:255],
        detail={
            "gateway": values.get("gateway", ""),
            "sandbox": values.get("sandbox"),
            "rotated_keys": [
                key for key in ("merchant_id", "api_key") if key in values and values[key]
            ],
        },
    )
    return _ok(gateway=_gateway_payload())


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_config_limits(request, caller):
    """Update the global service quotas (file sizes, timeout, throughput)."""
    from apps.adminpanel.restrictions import audit
    from apps.core import system_config
    from apps.core.system_config import ConfigError

    body = request.data or {}
    reason = _reason_or_owner(body, caller)
    if not isinstance(reason, str):
        return reason
    raw = body.get("limits")
    if not isinstance(raw, dict) or not raw:
        return _bad("تنظیمی ارسال نشده است.")
    try:
        limits = system_config.set_limits(raw, updated_by=caller)
    except ConfigError as exc:
        return _bad(str(exc))
    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="limits_cfg",
        target_id="service_limits",
        reason=reason[:255],
        detail={"limits": limits},
    )
    return _ok(limits=limits)


# --- card-to-card management ----------------------------------------------


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_cards(request, caller):
    """List cards (GET) or register a new active card (POST, reason needed)."""
    from apps.adminpanel.restrictions import audit
    from apps.payments import card as card_module
    from apps.payments.models import CardInfo

    if request.method == "GET":
        return _ok(
            cards=[
                {
                    "id": row.pk,
                    "number": row.card_number,
                    "holder": row.card_holder,
                    "bank": row.bank_name,
                    "is_active": bool(row.is_active),
                    "daily_limit": int(row.daily_limit or 0),
                }
                for row in CardInfo.objects.all().order_by("-is_active", "-updated_at")
            ]
        )

    body = request.data or {}
    reason = _reason_or_owner(body, caller)
    if not isinstance(reason, str):
        return reason
    try:
        created = card_module.set_card(
            card_number=str(body.get("card_number", "")),
            card_holder=str(body.get("card_holder", "")),
            bank_name=str(body.get("bank_name", "")),
            daily_limit=body.get("daily_limit", 0),
            updated_by=caller,
        )
    except card_module.CardPaymentError as exc:
        return _bad(str(exc))
    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="card_update",
        target_id=str(created.pk),
        reason=reason[:255],
        detail={
            "op": "create",
            "number": created.card_number,
            "daily_limit": int(created.daily_limit or 0),
        },
    )
    return _ok(card={"id": created.pk, "number": created.card_number})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_card_update(request, caller):
    """Edit one card row (holder, bank, number, daily limit, active state)."""
    from apps.adminpanel.restrictions import audit
    from apps.payments import card as card_module

    body = request.data or {}
    reason = _reason_or_owner(body, caller)
    if not isinstance(reason, str):
        return reason
    try:
        card_id = int(body.get("id", 0))
    except (TypeError, ValueError):
        return _bad("شناسه کارت نامعتبر است.")
    fields = body.get("fields")
    if not isinstance(fields, dict) or not fields:
        return _bad("تغییری ارسال نشده است.")
    try:
        updated = card_module.update_card(card_id=card_id, fields=fields, updated_by=caller)
    except card_module.CardPaymentError as exc:
        return _bad(str(exc))
    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="card_update",
        target_id=str(updated.pk),
        reason=reason[:255],
        detail={"op": "update", "fields": sorted(fields)},
    )
    return _ok(
        card={
            "id": updated.pk,
            "number": updated.card_number,
            "holder": updated.card_holder,
            "bank": updated.bank_name,
            "is_active": bool(updated.is_active),
            "daily_limit": int(updated.daily_limit or 0),
        }
    )

"""Business logic of the commercial engine.

Three services live here, all stateless and callable from anywhere:

* :class:`PlanService` — CRUD over :class:`apps.subscriptions.models.Plan`
  including the per-plan quota/feature payloads, with a mandatory ``reason``
  and an audit row for every mutation;
* :class:`CouponService` — creation, validation, application and idempotent
  consumption of promotion codes;
* :class:`QuotaService` — daily usage counters backed by
  :class:`~apps.billing.models.ToolUsage`, enforcing the plan's
  ``tool_uses_per_day`` / ``downloads_per_day`` quotas.

The plan *model* stays in ``apps.subscriptions`` (payments FKs point there);
this module is the commercial layer that owns how it is edited and sold.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.core.permissions import default_platform

from .models import Coupon, CouponKind, CouponRedemption, ToolUsage, UsageScope

logger = logging.getLogger(__name__)

#: Quota keys a plan may carry (absent / ``0`` = unlimited).
PLAN_QUOTA_KEYS = ("file_max_mb", "tool_uses_per_day", "downloads_per_day")

#: Upper bound for any numeric quota (guards typos like 10**12).
QUOTA_MAX = 10_000_000

#: Plan fields :meth:`PlanService.update` accepts (``code`` is immutable).
PLAN_EDITABLE = (
    "title",
    "description",
    "price",
    "duration_days",
    "sort_order",
    "quotas",
    "features",
    "is_default",
)

_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,49}$")
_FEATURE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class BillingError(Exception):
    """Raised when a billing operation cannot be completed."""


class QuotaError(Exception):
    """Raised when a daily plan quota is exhausted."""


def _require_reason(reason: str, *, actor: str = "") -> str:
    """Validate the audit reason (the owner may omit it; it is still logged).

    Args:
        reason: Raw reason string from the admin.
        actor: Admin id — the main admin is exempt from the mandatory
            reason, normal admins are not.

    Returns:
        The stripped reason (``"—"`` when the owner omitted it).

    Raises:
        BillingError: When a non-owner admin sends an empty reason.
    """
    from apps.core.permissions import is_main_admin

    text = str(reason or "").strip()
    if text:
        return text[:255]
    if actor and is_main_admin(str(actor)):
        return "—"
    raise BillingError("دلیل عملیات الزامی است.")


def _audit(*, admin_id: str, action: str, target_id: str, reason: str, detail: dict) -> None:
    """Append one immutable audit row (never raises into the caller)."""
    from apps.adminpanel.restrictions import audit

    try:
        audit(
            admin_id=str(admin_id),
            platform=default_platform(),
            action=action,
            target_id=str(target_id)[:191],
            reason=reason,
            detail=detail,
        )
    except Exception:  # pragma: no cover - audit must not break the operation
        logger.exception("Audit row %s for %s failed", action, target_id)


def _active_plan_payload(field: str, *, user_id: str, platform: str | None = None) -> dict:
    """Return a JSON payload (``quotas``/``features``) of the active plan.

    Args:
        field: Plan attribute to read.
        user_id: Platform user id.
        platform: Platform name.

    Returns:
        ``{}`` without a valid subscription (fail-open on every failure, so
        a store problem can never break a tool run).
    """
    try:
        from apps.subscriptions.services import SubscriptionService

        subscription = SubscriptionService.current(user_id=user_id, platform=platform)
    except Exception as exc:  # pragma: no cover - never break a tool run
        logger.warning("Plan payload %s failed for %s: %s", field, user_id, exc)
        return {}
    if subscription is None or subscription.plan is None:
        return {}
    payload = getattr(subscription.plan, field, {})
    return dict(payload) if isinstance(payload, dict) else {}


def plan_quotas(*, user_id: str, platform: str | None = None) -> dict[str, int]:
    """Return the quota payload of the user's active plan (``{}`` when none)."""
    return _active_plan_payload("quotas", user_id=user_id, platform=platform)


def plan_features(*, user_id: str, platform: str | None = None) -> dict[str, bool]:
    """Return the feature flags of the user's active plan (``{}`` when none)."""
    return _active_plan_payload("features", user_id=user_id, platform=platform)


class PlanService:
    """Commercial CRUD over the subscription plans."""

    # --- serialisation ---

    @staticmethod
    def as_dict(plan) -> dict[str, Any]:
        """Return the API shape of one plan.

        Args:
            plan: A :class:`~apps.subscriptions.models.Plan`.

        Returns:
            Dict with pricing, quotas, features and subscriber counts.
        """

        now = timezone.now()
        return {
            "id": plan.pk,
            "code": plan.code,
            "title": plan.title,
            "description": plan.description,
            "price": int(plan.price),
            "currency": plan.currency,
            "duration_days": int(plan.duration_days),
            "is_active": bool(plan.is_active),
            "is_default": bool(plan.is_default),
            "sort_order": int(plan.sort_order),
            "quotas": dict(plan.quotas or {}),
            "features": dict(plan.features or {}),
            "subscribers_active": plan.subscriptions.filter(
                is_active=True, expires_at__gt=now
            ).count(),
            "subscribers_total": plan.subscriptions.count(),
        }

    @staticmethod
    def list(*, include_archived: bool = True) -> list[dict[str, Any]]:
        """Return every plan as dicts (``include_archived=False`` hides rows
        the shop no longer sells)."""
        from apps.subscriptions.models import Plan

        qs = Plan.objects.all()
        if not include_archived:
            qs = qs.filter(is_active=True)
        return [PlanService.as_dict(plan) for plan in qs]

    # --- validation ---

    @staticmethod
    def validate_quotas(raw: Any) -> dict[str, int]:
        """Validate the per-plan quota payload.

        Args:
            raw: Candidate mapping (``None``/empty → ``{}``).

        Returns:
            A clean mapping; zero values are dropped (= unlimited).

        Raises:
            BillingError: On unknown keys or non-numeric/out-of-range values.
        """
        if raw in (None, "", {}):
            return {}
        if not isinstance(raw, dict):
            raise BillingError("سقف‌ها باید یک شیء باشند.")
        out: dict[str, int] = {}
        for key, value in raw.items():
            name = str(key).strip()
            if name not in PLAN_QUOTA_KEYS:
                raise BillingError(f"سقف ناشناخته: {name}")
            if isinstance(value, bool):
                raise BillingError(f"{name} باید عدد باشد.")
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise BillingError(f"{name} باید عدد باشد.") from exc
            if not 0 <= number <= QUOTA_MAX:
                raise BillingError(f"{name} باید بین 0 و {QUOTA_MAX:,} باشد.")
            if number:
                out[name] = number
        return out

    @staticmethod
    def validate_features(raw: Any) -> dict[str, bool]:
        """Validate the per-plan feature-flag payload.

        Args:
            raw: Candidate mapping (``None``/empty → ``{}``).

        Returns:
            A clean ``{feature: bool}`` mapping (absent feature = allowed).

        Raises:
            BillingError: On malformed keys/values.
        """
        if raw in (None, "", {}):
            return {}
        if not isinstance(raw, dict):
            raise BillingError("امکانات باید یک شیء باشند.")
        out: dict[str, bool] = {}
        for key, value in raw.items():
            name = str(key).strip().lower()
            if not _FEATURE_RE.match(name):
                raise BillingError(f"نام امکان نامعتبر است: {key}")
            out[name] = bool(value)
        return out

    @staticmethod
    def _validate_duration(duration_days: int) -> int:
        try:
            days = int(duration_days)
        except (TypeError, ValueError) as exc:
            raise BillingError("مدت اشتراک باید عدد باشد.") from exc
        if not 1 <= days <= 365:
            raise BillingError("مدت اشتراک باید بین ۱ تا ۳۶۵ روز باشد.")
        return days

    # --- mutations (each writes an audit row with a mandatory reason) ---

    @staticmethod
    @transaction.atomic
    def create(
        *,
        code: str,
        title: str,
        price: int,
        duration_days: int,
        description: str = "",
        sort_order: int = 0,
        quotas: Any = None,
        features: Any = None,
        actor: str,
        reason: str,
    ):
        """Create a plan (SuperAdmin operation).

        Args:
            code: Unique machine code (lowercase slug).
            title: Persian title.
            price: Price in rials (≥0).
            duration_days: 1–365.
            description: Optional description.
            sort_order: Listing order.
            quotas: Per-plan quota payload (see :meth:`validate_quotas`).
            features: Per-plan feature flags (see :meth:`validate_features`).
            actor: Admin id performing the change.
            reason: Mandatory audit reason.

        Returns:
            The created :class:`~apps.subscriptions.models.Plan`.

        Raises:
            BillingError: On invalid input, a duplicate code or a missing
                reason.
        """
        from apps.subscriptions.models import Plan

        reason = _require_reason(reason, actor=actor)
        clean_code = str(code or "").strip().lower()
        if not _CODE_RE.match(clean_code):
            raise BillingError("کد پلن باید فقط حروف کوچک، عدد، خط تیره یا زیرخط باشد.")
        if not str(title or "").strip():
            raise BillingError("عنوان پلن الزامی است.")
        try:
            price_value = int(price)
        except (TypeError, ValueError) as exc:
            raise BillingError("قیمت باید عدد باشد.") from exc
        if price_value < 0:
            raise BillingError("قیمت نمی‌تواند منفی باشد.")
        if Plan.objects.filter(code=clean_code).exists():
            raise BillingError("این کد پلن قبلاً ثبت شده است.")
        plan = Plan.objects.create(
            code=clean_code,
            title=str(title).strip()[:64],
            description=str(description or "").strip()[:255],
            price=price_value,
            duration_days=PlanService._validate_duration(duration_days),
            sort_order=max(0, int(sort_order or 0)),
            quotas=PlanService.validate_quotas(quotas),
            features=PlanService.validate_features(features),
        )
        _audit(
            admin_id=actor,
            action="plan_create",
            target_id=clean_code,
            reason=reason,
            detail={"price": price_value, "duration_days": int(plan.duration_days)},
        )
        logger.info("Plan %s created by %s", clean_code, actor)
        return plan

    @staticmethod
    @transaction.atomic
    def update(plan_id: int, fields: dict, *, actor: str, reason: str):
        """Edit a plan in place (price, duration, quotas, features …).

        Args:
            plan_id: Target plan id.
            fields: Subset of :data:`PLAN_EDITABLE`.
            actor: Admin id performing the change.
            reason: Mandatory audit reason (price changes are audited).

        Returns:
            The updated plan.

        Raises:
            BillingError: When the plan is missing, a field is unknown or a
                value fails validation.
        """
        from apps.subscriptions.models import Plan

        reason = _require_reason(reason, actor=actor)
        plan = Plan.objects.filter(pk=plan_id).first()
        if plan is None:
            raise BillingError("پلن مورد نظر یافت نشد.")
        if not isinstance(fields, dict) or not fields:
            raise BillingError("تغییری ارسال نشده است.")
        unknown = set(fields) - set(PLAN_EDITABLE)
        if unknown:
            raise BillingError(f"فیلد غیرمجاز: {', '.join(sorted(unknown))}")

        before_price = int(plan.price)
        for key, value in fields.items():
            if key == "price":
                try:
                    price_value = int(value)
                except (TypeError, ValueError) as exc:
                    raise BillingError("قیمت باید عدد باشد.") from exc
                if price_value < 0:
                    raise BillingError("قیمت نمی‌تواند منفی باشد.")
                plan.price = price_value
            elif key == "duration_days":
                plan.duration_days = PlanService._validate_duration(value)
            elif key == "quotas":
                plan.quotas = PlanService.validate_quotas(value)
            elif key == "features":
                plan.features = PlanService.validate_features(value)
            elif key == "sort_order":
                plan.sort_order = max(0, int(value or 0))
            elif key == "is_default":
                plan.is_default = bool(value)
            else:  # title / description
                text = str(value or "").strip()
                if key == "title" and not text:
                    raise BillingError("عنوان پلن الزامی است.")
                setattr(plan, key, text[: 64 if key == "title" else 255])
        try:
            plan.full_clean()
        except ValidationError as exc:  # Django's own model validation
            raise BillingError("; ".join(str(v) for v in exc.messages)) from exc
        plan.save()
        if plan.is_default:
            Plan.objects.exclude(pk=plan.pk).update(is_default=False)
        _audit(
            admin_id=actor,
            action="plan_update",
            target_id=plan.code,
            reason=reason,
            detail={
                "fields": sorted(fields),
                "price_before": before_price,
                "price": int(plan.price),
            },
        )
        return plan

    @staticmethod
    @transaction.atomic
    def set_active(plan_id: int, *, active: bool, actor: str, reason: str):
        """Activate or archive a plan (archive keeps purchase history intact).

        Args:
            plan_id: Target plan id.
            active: ``True`` = activate, ``False`` = archive.
            actor: Admin id performing the change.
            reason: Mandatory audit reason.

        Returns:
            The updated plan.

        Raises:
            BillingError: When the plan is missing, the reason is empty or
                the last selling plan (the default) would be archived.
        """
        from apps.subscriptions.models import Plan

        reason = _require_reason(reason, actor=actor)
        plan = Plan.objects.filter(pk=plan_id).first()
        if plan is None:
            raise BillingError("پلن مورد نظر یافت نشد.")
        if not active and plan.is_default:
            raise BillingError("پلن پیش‌فرض نمی‌تواند بایگانی شود.")
        if not active and Plan.objects.filter(is_active=True).count() <= 1:
            raise BillingError("حداقل یک پلن فعال باید باقی بماند.")
        plan.is_active = bool(active)
        plan.save(update_fields=["is_active", "updated_at"])
        _audit(
            admin_id=actor,
            action="plan_state",
            target_id=plan.code,
            reason=reason,
            detail={"is_active": bool(active)},
        )
        return plan


class CouponService:
    """Creation, validation and consumption of promotion codes."""

    # --- helpers ---

    @staticmethod
    def normalize(code: str) -> str:
        """Return the canonical form of a typed code (trim + lowercase)."""
        return str(code or "").strip().lower()

    @staticmethod
    def find(code: str) -> Coupon | None:
        """Return the *stored* coupon for a typed code (no eligibility check).

        Args:
            code: Code typed by the user.

        Returns:
            The :class:`Coupon`, or ``None``.
        """
        normalized = CouponService.normalize(code)
        if not normalized:
            return None
        return Coupon.objects.filter(code=normalized).first()

    @staticmethod
    def has_paid_before(*, user_id: str, platform: str | None = None) -> bool:
        """Return whether the user has ever completed a payment.

        Used by ``first_time_only`` coupons: an approved plan receipt, a paid
        invoice or a paid wallet top-up all count as "not a first purchase".

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            ``True`` when any paid record exists.
        """
        from apps.payments.models import (
            Payment,
            PaymentRequest,
            PaymentRequestStatus,
            TopUp,
            TopUpStatus,
        )

        platform = platform or default_platform()
        user_id = str(user_id)
        if PaymentRequest.objects.filter(
            user_id=user_id, platform=platform, status=PaymentRequestStatus.APPROVED
        ).exists():
            return True
        if Payment.objects.filter(user_id=user_id, platform=platform, status="paid").exists():
            return True
        return TopUp.objects.filter(
            user_id=user_id, platform=platform, status=TopUpStatus.PAID
        ).exists()

    @staticmethod
    def validate(
        *,
        code: str,
        user_id: str,
        plan=None,
        platform: str | None = None,
    ) -> Coupon:
        """Check a coupon against every eligibility rule.

        Args:
            code: Code typed by the user.
            user_id: The buyer.
            plan: Plan being bought (for ``min_amount``).
            platform: Platform name.

        Returns:
            The usable :class:`Coupon`.

        Raises:
            BillingError: With a Persian reason — unknown, inactive, expired,
                exhausted, already redeemed by this user, below the minimum
                purchase, or not a first purchase.
        """
        coupon = CouponService.find(code)
        if coupon is None:
            raise BillingError("کد تخفیف معتبر نیست.")
        if not coupon.is_active:
            raise BillingError("این کد تخفیف غیرفعال شده است.")
        if coupon.is_expired:
            raise BillingError("این کد تخفیف منقضی شده است.")
        if coupon.uses_left == 0:
            raise BillingError("سقف استفاده از این کد تخفیف تکمیل شده است.")
        platform = platform or default_platform()
        redeemed = CouponRedemption.objects.filter(
            coupon=coupon, platform=platform, user_id=str(user_id)
        ).exists()
        if redeemed:
            raise BillingError("شما قبلاً از این کد تخفیف استفاده کرده‌اید.")
        if plan is not None and coupon.min_amount:
            if int(plan.price) < int(coupon.min_amount):
                raise BillingError(
                    f"این کد فقط برای خریدهای بالای {int(coupon.min_amount):,} ریال فعال است."
                )
        if coupon.first_time_only and CouponService.has_paid_before(
            user_id=user_id, platform=platform
        ):
            raise BillingError("این کد فقط برای خرید اول مشتریان فعال است.")
        return coupon

    @staticmethod
    def applicable(*, code: str, user_id: str, plan=None, platform: str | None = None):
        """Return the coupon when it *may* be applied, else ``None``.

        ``quote()`` uses this so an ineligible code degrades to "no discount"
        (the same behaviour legacy ``Discount`` codes always had) instead of
        aborting the purchase.
        """
        try:
            return CouponService.validate(code=code, user_id=user_id, plan=plan, platform=platform)
        except BillingError:
            return None

    # --- mutations ---

    @staticmethod
    @transaction.atomic
    def create(
        *,
        code: str,
        value: int,
        kind: str = "percent",  # CouponKind.PERCENT (mypy cannot see TextChoices)
        title: str = "",
        min_amount: int = 0,
        first_time_only: bool = False,
        max_uses: int | None = None,
        expires_at=None,
        actor: str,
        reason: str,
    ) -> Coupon:
        """Create a promotion coupon.

        Args:
            code: Unique code (lowercase slug).
            kind: ``percent`` (1–100) or ``fixed`` (rials).
            value: Discount size in ``kind``'s unit.
            title: Optional Persian label.
            min_amount: Minimum plan price the code applies to.
            first_time_only: Restrict to buyers with no prior payment.
            max_uses: Total cap (``None`` = unlimited).
            expires_at: Aware or naive expiry instant (naive = local time).
            actor: Admin id creating it.
            reason: Mandatory audit reason.

        Returns:
            The created :class:`Coupon`.

        Raises:
            BillingError: On invalid input, duplicate code or missing reason.
        """
        reason = _require_reason(reason, actor=actor)
        normalized = CouponService.normalize(code)
        if not _CODE_RE.match(normalized):
            raise BillingError("کد تخفیف باید فقط حروف کوچک، عدد، خط تیره یا زیرخط باشد.")
        if Coupon.objects.filter(code=normalized).exists():
            raise BillingError("این کد تخفیف قبلاً ثبت شده است.")
        clean_kind = str(kind or "").strip().lower()
        if clean_kind not in CouponKind.values:
            raise BillingError("نوع تخفیف باید percent یا fixed باشد.")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise BillingError("مقدار تخفیف باید عدد باشد.") from exc
        if clean_kind == CouponKind.PERCENT and not 1 <= number <= 100:
            raise BillingError("تخفیف درصدی باید بین ۱ تا ۱۰۰ باشد.")
        if clean_kind == CouponKind.FIXED and number < 1:
            raise BillingError("مبلغ تخفیف باید بزرگ‌تر از صفر باشد.")
        try:
            floor = int(min_amount or 0)
        except (TypeError, ValueError) as exc:
            raise BillingError("حداقل مبلغ باید عدد باشد.") from exc
        if floor < 0:
            raise BillingError("حداقل مبلغ نمی‌تواند منفی باشد.")
        if max_uses is not None:
            try:
                cap = int(max_uses)
            except (TypeError, ValueError) as exc:
                raise BillingError("سقف استفاده باید عدد باشد.") from exc
            if cap < 1:
                raise BillingError("سقف استفاده باید حداقل ۱ باشد.")
            max_uses = cap
        if expires_at is not None and timezone.is_naive(expires_at):
            expires_at = timezone.make_aware(expires_at)
        coupon = Coupon.objects.create(
            code=normalized,
            title=str(title or "").strip()[:64],
            kind=clean_kind,
            value=number,
            min_amount=floor,
            first_time_only=bool(first_time_only),
            max_uses=max_uses,
            expires_at=expires_at,
            created_by=str(actor or ""),
        )
        _audit(
            admin_id=actor,
            action="coupon_create",
            target_id=normalized,
            reason=reason,
            detail={
                "kind": clean_kind,
                "value": number,
                "max_uses": max_uses,
                "expires_at": coupon.expires_at.isoformat() if coupon.expires_at else "",
            },
        )
        return coupon

    @staticmethod
    @transaction.atomic
    def set_active(coupon_id: int, *, active: bool, actor: str, reason: str) -> Coupon:
        """Activate or deactivate a coupon.

        Args:
            coupon_id: Target coupon id.
            active: New state.
            actor: Admin id performing the change.
            reason: Mandatory audit reason.

        Returns:
            The updated :class:`Coupon`.

        Raises:
            BillingError: When the coupon is missing or the reason is empty.
        """
        reason = _require_reason(reason, actor=actor)
        coupon = Coupon.objects.filter(pk=coupon_id).first()
        if coupon is None:
            raise BillingError("کد تخفیف پیدا نشد.")
        coupon.is_active = bool(active)
        coupon.save(update_fields=["is_active", "updated_at"])
        _audit(
            admin_id=actor,
            action="coupon_state",
            target_id=coupon.code,
            reason=reason,
            detail={"is_active": bool(active)},
        )
        return coupon

    @staticmethod
    @transaction.atomic
    def consume(
        *, code: str, user_id: str, platform: str | None = None, amount: int = 0
    ) -> CouponRedemption | None:
        """Record one redemption (idempotent per user and coupon).

        Called when the payment actually settles — replaying the same
        settlement records one redemption, never two, because the unique
        ``(coupon, platform, user_id)`` row is the source of truth for
        ``used_count``.

        Args:
            code: The code the buyer quoted.
            user_id: Buyer platform id.
            platform: Platform name.
            amount: Rials discounted.

        Returns:
            The redemption row, or ``None`` when the code is unknown.
        """
        coupon = CouponService.find(code)
        if coupon is None:
            return None
        platform = platform or default_platform()
        redemption, created = CouponRedemption.objects.get_or_create(
            coupon=coupon,
            platform=platform,
            user_id=str(user_id),
            defaults={"amount": int(amount)},
        )
        if created:
            Coupon.objects.filter(pk=coupon.pk).update(used_count=F("used_count") + 1)
            logger.info("Coupon %s redeemed by %s:%s", coupon.code, platform, user_id)
            from apps.logs.models import EventLog
            from apps.logs.services import EventLogService

            EventLogService.record(
                event=EventLog.COUPON_REDEEMED,
                summary=(
                    "{who} — کد تخفیف «"
                    + str(coupon.code)
                    + "» استفاده شد ("
                    + f"{int(amount):,} ریال)"
                ),
                user_id=str(user_id),
                platform=platform,
                detail={
                    "code": coupon.code,
                    "kind": coupon.kind,
                    "value": int(coupon.value),
                    "amount": int(amount),
                },
                ref_kind="coupon",
                ref_id=coupon.code,
            )
        return redemption

    @staticmethod
    def as_dict(coupon: Coupon) -> dict[str, Any]:
        """Serialize one coupon for the admin API."""
        return {
            "id": coupon.pk,
            "code": coupon.code,
            "title": coupon.title,
            "kind": coupon.kind,
            "value": int(coupon.value),
            "min_amount": int(coupon.min_amount),
            "first_time_only": bool(coupon.first_time_only),
            "max_uses": coupon.max_uses,
            "used_count": int(coupon.used_count),
            "uses_left": coupon.uses_left,
            "is_active": bool(coupon.is_active),
            "is_expired": coupon.is_expired,
            "expires_at": coupon.expires_at.isoformat() if coupon.expires_at else "",
            "created_at": coupon.created_at.isoformat(),
        }

    @staticmethod
    def list_all() -> list[dict[str, Any]]:
        """Return every coupon as an API dict (newest first)."""
        return [CouponService.as_dict(coupon) for coupon in Coupon.objects.all()]


class QuotaService:
    """Daily usage counters that enforce the plan's quota payload."""

    #: Quota key each scope is capped by (literals == UsageScope values;
    #: plain strings keep this mypy-clean without django-stubs).
    SCOPE_KEYS: dict[str, str] = {
        "tool": "tool_uses_per_day",
        "download": "downloads_per_day",
    }

    #: Persian refusal per scope (one wording everywhere).
    MESSAGES: dict[str, str] = {
        "tool": (
            "⛔️ سقف روزانه استفاده از ابزارها برای این اشتراک تمام شده است.\n"
            "فردا دوباره تلاش کنید یا پلن بالاتر بگیرید."
        ),
        "download": (
            "⛔️ سقف دانلود روزانه برای این اشتراک تمام شده است.\n"
            "فردا دوباره تلاش کنید یا پلن بالاتر بگیرید."
        ),
    }

    @staticmethod
    def plan_quotas(*, user_id: str, platform: str | None = None) -> dict[str, int]:
        """Return the quota payload of the user's *active* plan.

        Args:
            user_id: Platform user id.
            platform: Platform name.

        Returns:
            ``{}`` without a valid subscription (fail-open: unlimited).
        """
        return plan_quotas(user_id=user_id, platform=platform)

    @staticmethod
    def file_max_bytes(*, user_id: str, platform: str | None = None) -> int | None:
        """Return the plan's file-size ceiling in bytes, or ``None``.

        ``None`` means "no plan quota — keep the role/global limit", so the
        existing free/premium size gate is untouched unless an admin sets a
        ``file_max_mb`` quota.
        """
        quotas = QuotaService.plan_quotas(user_id=user_id, platform=platform)
        try:
            megabytes = int(quotas.get("file_max_mb") or 0)
        except (TypeError, ValueError):
            return None
        return megabytes * 1024 * 1024 if megabytes > 0 else None

    @staticmethod
    def feature_allowed(*, user_id: str, platform: str | None = None, feature: str) -> bool:
        """Return whether the user's active plan allows a feature flag.

        A plan that never mentions the flag keeps it allowed (the seeded
        plans ship without flags, so today's behaviour is unchanged); only an
        explicit ``{"flag": false}`` denies it.

        Args:
            user_id: Platform user id.
            platform: Platform name.
            feature: Flag name (``url_downloader``, …).

        Returns:
            ``True`` when the feature may run.
        """
        flags = plan_features(user_id=user_id, platform=platform)
        allowed = flags.get(str(feature).strip().lower())
        return True if allowed is None else bool(allowed)

    @staticmethod
    def usage_today(*, user_id: str, platform: str | None = None, scope: str) -> int:
        """Count today's recorded operations for one scope.

        Args:
            user_id: Platform user id.
            platform: Platform name.
            scope: ``tool`` or ``download``.

        Returns:
            Number of rows recorded since local midnight.
        """
        today = timezone.localdate()
        return ToolUsage.objects.filter(
            platform=(platform or default_platform()),
            user_id=str(user_id),
            scope=scope,
            created_at__date=today,
        ).count()

    @staticmethod
    def consume(
        *,
        user_id: str,
        platform: str | None = None,
        scope: str = "tool",
        action: str = "",
        detail: dict | None = None,
    ) -> int:
        """Record one operation, refusing it when the daily cap is spent.

        Every attempt — allowed or refused — lands in the event log: a
        successful run as ``tool_usage``, a refusal as ``quota_exceeded``
        (escalated to ``alert`` severity once the user passes
        :data:`~apps.logs.services.ABUSE_THRESHOLD` refusals today).

        Args:
            user_id: Platform user id.
            platform: Platform name.
            scope: ``tool`` (file tools) or ``download`` (URL downloads).
            action: Concrete action id for the analytics dashboard.
            detail: Extra context (file name, size …) kept with both events.

        Returns:
            The number of operations recorded today (including this one).

        Raises:
            QuotaError: When the plan's cap for the scope is already reached.
        """
        from apps.logs.models import EventLog
        from apps.logs.services import ABUSE_THRESHOLD, EventLogService

        clean_scope = str(scope or "tool")
        if clean_scope not in UsageScope.values:
            clean_scope = "tool"
        quotas = QuotaService.plan_quotas(user_id=user_id, platform=platform)
        key = QuotaService.SCOPE_KEYS[clean_scope]
        try:
            cap = int(quotas.get(key) or 0)
        except (TypeError, ValueError):
            cap = 0
        used = QuotaService.usage_today(user_id=user_id, platform=platform, scope=clean_scope)
        if cap > 0 and used >= cap:
            attempt = (
                EventLogService.today_count(
                    event=EventLog.QUOTA_EXCEEDED, user_id=user_id, platform=platform
                )
                + 1
            )
            severity = (
                EventLog.SEVERITY_ALERT if attempt >= ABUSE_THRESHOLD else EventLog.SEVERITY_WARNING
            )
            label = str(action or clean_scope)
            refused = dict(detail or {})
            refused.update({"scope": clean_scope, "action": label, "attempt": attempt})
            if severity == EventLog.SEVERITY_ALERT:
                refused["abuse"] = True
            EventLogService.record(
                event=EventLog.QUOTA_EXCEEDED,
                summary=f"⛔️ {{who}} — سقف روزانه «{label}» تمام شد (تلاش {attempt})",
                user_id=str(user_id),
                platform=platform,
                severity=severity,
                detail=refused,
            )
            raise QuotaError(QuotaService.MESSAGES[clean_scope])
        ToolUsage.objects.create(
            platform=(platform or default_platform()),
            user_id=str(user_id),
            scope=clean_scope,
            action=str(action or "")[:50],
        )
        label = str(action or clean_scope)
        size = ""
        try:
            size_bytes = int((detail or {}).get("size_bytes") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        if size_bytes > 0:
            size = f" — {size_bytes / (1024 * 1024):.1f}MB"
        EventLogService.record(
            event=EventLog.TOOL_USAGE,
            summary=f"🛠 {{who}} — {label}{size} اجرا شد",
            user_id=str(user_id),
            platform=platform,
            detail={
                "scope": clean_scope,
                "action": label,
                "used_today": used + 1,
                "cap": cap,
                **(detail or {}),
            },
        )
        return used + 1


__all__ = [
    "BillingError",
    "CouponService",
    "PlanService",
    "QuotaError",
    "QuotaService",
    "plan_features",
    "plan_quotas",
]

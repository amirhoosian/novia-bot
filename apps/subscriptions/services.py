"""Business logic for plans, subscriptions, discounts and exemptions."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.core.permissions import default_platform

from .models import Discount, Exemption, Plan, Subscription

logger = logging.getLogger(__name__)

#: The three plans seeded on a fresh install.
DEFAULT_PLANS: tuple[dict, ...] = (
    {
        "code": "free",
        "title": "رایگان",
        "description": "دسترسی پایه به ابزارهای آفلاین",
        "price": 0,
        "duration_days": 30,
        "sort_order": 1,
        "is_default": True,
    },
    {
        "code": "pro",
        "title": "حرفه‌ای",
        "description": "همه ابزارهای فایل + اولویت پاسخ‌گویی",
        "price": 50000,
        "duration_days": 30,
        "sort_order": 2,
    },
    {
        "code": "premium",
        "title": "ویژه",
        "description": "دسترسی کامل + پشتیبانی اختصاصی",
        "price": 150000,
        "duration_days": 30,
        "sort_order": 3,
    },
)


class SubscriptionError(Exception):
    """Raised when a subscription operation cannot be completed."""


@dataclass(frozen=True)
class Quote:
    """Result of pricing a plan for a user (base price minus discount)."""

    plan: Plan
    base_price: int
    discount_amount: int
    final_price: int
    discount_code: str = ""
    is_exempt: bool = False

    @property
    def is_free(self) -> bool:
        """Whether the user pays nothing."""
        return self.final_price == 0


class SubscriptionService:
    """Stateless service for plans and subscriptions."""

    # --- plans ---

    @staticmethod
    def seed_default_plans() -> int:
        """Create the three default plans if they do not exist yet.

        Returns:
            The number of plans created.
        """
        created = 0
        for spec in DEFAULT_PLANS:
            _, was_created = Plan.objects.get_or_create(
                code=spec["code"],
                defaults={
                    "title": spec["title"],
                    "description": spec["description"],
                    "price": spec["price"],
                    "duration_days": spec["duration_days"],
                    "sort_order": spec["sort_order"],
                    "is_default": spec.get("is_default", False),
                },
            )
            created += int(was_created)
        return created

    @staticmethod
    def active_plans() -> list[Plan]:
        """Return all purchasable plans ordered by price."""
        return list(Plan.objects.filter(is_active=True))

    @staticmethod
    def get_plan(code_or_id: str) -> Plan | None:
        """Look a plan up by code or numeric id.

        Args:
            code_or_id: Plan code (e.g. ``pro``) or id.

        Returns:
            The :class:`Plan`, or ``None`` when not found.
        """
        text = str(code_or_id).strip()
        plan = Plan.objects.filter(code=text).first()
        if plan is not None:
            return plan
        if text.isdigit():
            return Plan.objects.filter(pk=int(text)).first()
        return None

    @staticmethod
    def create_plan(
        *,
        code: str,
        title: str,
        price: int,
        duration_days: int,
        description: str = "",
    ) -> Plan:
        """Create a custom plan (admin operation).

        Args:
            code: Unique machine code.
            title: Persian title.
            price: Price in IRR (≥0).
            duration_days: Duration between 1 and 365.
            description: Optional description.

        Returns:
            The created :class:`Plan`.

        Raises:
            SubscriptionError: If the duration is out of range or the code exists.
        """
        if not 1 <= int(duration_days) <= 365:
            raise SubscriptionError("مدت اشتراک باید بین ۱ تا ۳۶۵ روز باشد.")
        if Plan.objects.filter(code=code).exists():
            raise SubscriptionError("این کد پلن قبلاً ثبت شده است.")
        return Plan.objects.create(
            code=code,
            title=title,
            price=int(price),
            duration_days=int(duration_days),
            description=description,
        )

    # --- discounts & exemptions ---

    @staticmethod
    def find_discount(code: str) -> Discount | None:
        """Return a usable discount by code, or ``None``.

        Args:
            code: The discount code typed by the user.
        """
        discount = Discount.objects.filter(code=str(code).strip().lower()).first()
        if discount is None or not discount.is_usable:
            return None
        return discount

    @staticmethod
    def is_exempt(*, user_id: str, plan_code: str = "", platform: str | None = None) -> bool:
        """Return whether a user is exempt from paying for a plan.

        Args:
            user_id: Platform user id.
            plan_code: Plan code (empty = any plan).
            platform: Platform name.
        """
        platform = platform or default_platform()
        qs = Exemption.objects.filter(user_id=str(user_id), platform=platform, is_active=True)
        return qs.filter(plan_code__in=["", plan_code]).exists()

    # --- pricing ---

    @staticmethod
    def quote(*, user_id: str, plan: Plan, discount_code: str = "") -> Quote:
        """Price a plan for a user, applying discount and exemption.

        A typed code is matched against the commercial coupon engine first
        (:mod:`apps.billing`), then against the legacy ``Discount`` table.
        An ineligible coupon degrades to "no discount" instead of aborting the
        purchase — the same behaviour an unknown code always had.

        Args:
            user_id: Buyer id.
            plan: The plan being bought.
            discount_code: Optional discount code typed by the user.

        Returns:
            A :class:`Quote` with the final amount to charge.
        """
        base = int(plan.price)
        discount_amount = 0
        used_code = ""
        if discount_code:
            from apps.billing.services import CouponService

            coupon = CouponService.applicable(code=discount_code, user_id=user_id, plan=plan)
            if coupon is not None:
                discount_amount = base - coupon.final_price(base)
                used_code = coupon.code
            else:
                discount = SubscriptionService.find_discount(discount_code)
                if discount is not None:
                    discount_amount = base - discount.apply(base)
                    used_code = discount.code
        if SubscriptionService.is_exempt(user_id=user_id, plan_code=plan.code):
            discount_amount = base
        return Quote(
            plan=plan,
            base_price=base,
            discount_amount=discount_amount,
            final_price=max(0, base - discount_amount),
            discount_code=used_code,
            is_exempt=SubscriptionService.is_exempt(user_id=user_id, plan_code=plan.code),
        )

    # --- activation / cancellation ---

    @staticmethod
    @transaction.atomic
    def activate(
        *,
        user_id: str,
        plan: Plan,
        platform: str | None = None,
        source: str = "manual",
        payment=None,
        extend: bool = True,
        days: int | None = None,
    ) -> Subscription:
        """Activate (or extend) a subscription for a user.

        Args:
            user_id: Platform user id.
            plan: Plan to activate.
            platform: Platform name.
            source: ``payment``, ``admin``, ``exempt`` or ``manual``.
            payment: Optional related payment row.
            extend: When the user already has a valid subscription, extend it
                instead of replacing the expiry date.
            days: Override the plan duration (admin gifts use it so the number
                of days shown to the admin is the number of days granted).

        Returns:
            The created/updated :class:`Subscription`.
        """
        platform = platform or default_platform()
        subscription, _ = Subscription.objects.get_or_create(
            platform=platform,
            user_id=str(user_id),
            defaults={"plan": plan},
        )
        now = timezone.now()
        base = (
            subscription.expires_at
            if extend and subscription.expires_at and subscription.is_valid
            else now
        )
        duration = int(plan.duration_days) if days is None else int(days)
        subscription.plan = plan
        subscription.started_at = subscription.started_at or now
        subscription.expires_at = base + timedelta(days=duration)
        subscription.is_active = True
        subscription.source = source
        # A fresh activation re-arms the one-time expiry event for later.
        subscription.expiry_logged = False
        if payment is not None:
            subscription.payment = payment
        subscription.save()
        logger.info(
            "Subscription activated: %s:%s -> %s until %s",
            platform,
            user_id,
            plan.code,
            subscription.expires_at,
        )
        from apps.logs.models import EventLog
        from apps.logs.services import EventLogService

        EventLogService.record(
            event=EventLog.PLAN_ACTIVATED,
            summary=(
                "{who} — پلن «"
                + str(plan.title)
                + "» فعال شد تا "
                + (subscription.expires_at.strftime("%Y-%m-%d") if subscription.expires_at else "—")
            ),
            user_id=str(user_id),
            platform=platform,
            detail={
                "plan": plan.code,
                "source": source,
                "expires_at": (
                    subscription.expires_at.isoformat() if subscription.expires_at else ""
                ),
            },
            ref_kind="subscription",
            ref_id=str(subscription.pk),
        )
        return subscription

    @staticmethod
    def activate_from_payment(payment) -> Subscription:
        """Activate the plan a paid invoice refers to.

        Args:
            payment: A paid :class:`apps.payments.models.Payment`.

        Returns:
            The active :class:`Subscription`.

        Raises:
            SubscriptionError: If the plan no longer exists.
        """
        plan = Plan.objects.filter(code=payment.plan_code).first()
        if plan is None:
            raise SubscriptionError("پلن مورد نظر یافت نشد.")
        subscription = SubscriptionService.activate(
            user_id=payment.user_id,
            plan=plan,
            platform=payment.platform,
            source="payment",
            payment=payment,
        )
        # The coupon is consumed on settlement, not at quote time: an
        # abandoned invoice must not burn a redemption.
        code = str(getattr(payment, "discount_code", "") or "")
        if code:
            from apps.billing.services import CouponService

            CouponService.consume(
                code=code,
                user_id=payment.user_id,
                platform=payment.platform,
                amount=int(getattr(payment, "discount_amount", 0) or 0),
            )
        return subscription

    @staticmethod
    def get(*, user_id: str, platform: str | None = None) -> Subscription | None:
        """Return a user's subscription row (or ``None``).

        The first observation of an expired-but-active row records the
        ``plan_expired`` event (one-time, guarded by
        :attr:`~apps.subscriptions.models.Subscription.expiry_logged`).
        """
        platform = platform or default_platform()
        subscription = Subscription.objects.filter(platform=platform, user_id=str(user_id)).first()
        if (
            subscription is not None
            and subscription.is_active
            and subscription.is_expired
            and not subscription.expiry_logged
        ):
            subscription.expiry_logged = True
            subscription.save(update_fields=["expiry_logged", "updated_at"])
            from apps.logs.models import EventLog
            from apps.logs.services import EventLogService

            plan_title = subscription.plan.title if subscription.plan else "—"
            EventLogService.record(
                event=EventLog.PLAN_EXPIRED,
                summary=f"⏳ {{who}} — پلن «{plan_title}» منقضی شد",
                user_id=str(user_id),
                platform=platform,
                detail={
                    "plan": subscription.plan.code if subscription.plan else "",
                    "expired_at": (
                        subscription.expires_at.isoformat() if subscription.expires_at else ""
                    ),
                },
                ref_kind="subscription",
                ref_id=str(subscription.pk),
            )
        return subscription

    @staticmethod
    def current(*, user_id: str, platform: str | None = None) -> Subscription | None:
        """Return the user's subscription only when it is currently valid."""
        platform = platform or default_platform()
        subscription = SubscriptionService.get(user_id=user_id, platform=platform)
        if subscription is not None and subscription.is_valid:
            return subscription
        return None

    @staticmethod
    def cancel(*, user_id: str, platform: str | None = None) -> bool:
        """Cancel a user's subscription.

        Returns:
            ``True`` when a subscription was cancelled.
        """
        platform = platform or default_platform()
        subscription = SubscriptionService.get(user_id=user_id, platform=platform)
        if subscription is None:
            return False
        subscription.deactivate()
        return True

    @staticmethod
    def toggle(*, user_id: str, platform: str | None = None) -> bool | None:
        """Flip a subscription between active and inactive (admin action).

        Returns:
            The new active state, or ``None`` when the user has no subscription.
        """
        platform = platform or default_platform()
        subscription = SubscriptionService.get(user_id=user_id, platform=platform)
        if subscription is None:
            return None
        subscription.is_active = not subscription.is_active
        subscription.save(update_fields=["is_active", "updated_at"])
        return subscription.is_active

    @staticmethod
    def grant_free(
        *, user_id: str, platform: str | None = None, days: int | None = None
    ) -> Subscription:
        """Grant the free plan to a user (used by admins).

        Args:
            user_id: Platform user id.
            platform: Platform name.
            days: Duration actually granted; ``None`` uses the plan's own
                ``duration_days``. The panel's 7-day gift passes ``7`` so the
                message, the audit row and the expiry all agree.

        Returns:
            The active :class:`Subscription`.

        Raises:
            SubscriptionError: If the free plan is not seeded.
        """
        platform = platform or default_platform()
        plan = (
            Plan.objects.filter(code="free").first() or Plan.objects.filter(is_default=True).first()
        )
        if plan is None:
            raise SubscriptionError("پلن رایگان تعریف نشده است.")
        return SubscriptionService.activate(
            user_id=user_id,
            plan=plan,
            platform=platform,
            source="admin",
            days=days,
        )

    @staticmethod
    def stats() -> dict[str, int]:
        """Return subscription statistics for the admin panel.

        ``expires_at = NULL`` never expires (``Subscription.is_valid`` treats
        the row as valid), so those rows must count as active — filtering on
        ``expires_at__gt`` alone silently hides perpetual subscriptions.
        """
        from django.db.models import Q

        now = timezone.now()
        return {
            "total": Subscription.objects.count(),
            "active": Subscription.objects.filter(is_active=True)
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .count(),
            "expired": Subscription.objects.filter(expires_at__lt=now).count(),
            "exemptions": Exemption.objects.filter(is_active=True).count(),
            "discounts": Discount.objects.filter(is_active=True).count(),
        }

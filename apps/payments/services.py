"""Payment services: canonical state machine + configuration CRUD.

The authoritative layer for the new sales/payment system. Nothing outside
this module mutates :class:`PaymentMethod` / :class:`Card` / :class:`Gateway`
/ :class:`Order` / :class:`PurchasePayment` — the Admin WebApp and the
customer card-to-card flow go through it, which is what makes the state
machine enforced server-side instead of trusted from the browser.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.core.permissions import main_admin_id

from .bale import (
    SANDBOX_PROVIDER_TOKEN,
    BalePaymentService,
    PaymentError,
    PaymentNotReady,
    build_payload,
    currency,
    is_ready,
    parse_payload,
    provider_token,
)
from .exceptions import PurchasePaymentError
from .models import (
    Card,
    Gateway,
    Order,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    PurchasePayment,
)
from .topup import TopUpError

__all__ = [
    "BalePaymentService",
    "PaymentError",
    "PaymentNotReady",
    "SANDBOX_PROVIDER_TOKEN",
    "build_payload",
    "currency",
    "is_ready",
    "parse_payload",
    "provider_token",
]

logger = logging.getLogger(__name__)

CARD_MIN_AMOUNT = 10_000
CARD_MAX_AMOUNT = 100_000_000
CARD_RECEIPT_TIMEOUT_SECONDS = 15 * 60
GATEWAY_VERIFIED_CODES = {100, 101}

GATEWAY_OPERATIONAL_KEYS = {
    "sandbox",
    "merchant_id",
    "api_key",
    "callback_url",
    "currency",
    "title",
    "description",
    "verified_at",
}
GATEWAY_SECRET_KEYS = {"merchant_id", "api_key", "verified_at"}


class PaymentMethodError(Exception):
    """Raised when a payment-method operation cannot be completed."""


class CardError(Exception):
    """Raised when a card operation cannot be completed."""


class GatewayError(Exception):
    """Raised when a gateway operation cannot be completed."""


def _operator_label(updated_by: str = "") -> str:
    "Turn the caller id into an audit label (owner is ``owner``)."
    return str(updated_by or "").strip() or "system"


def _main_admin(platform: str | None = None) -> str:
    "Return the authoritative main-admin id for a platform."
    return main_admin_id(platform) or "system"


class PaymentMethodService:
    "CRUD + availability for configurable sales channels."

    @staticmethod
    def list_all(include_disabled: bool = False) -> list[PaymentMethod]:
        "Return methods in display order."
        queryset = PaymentMethod.objects.order_by("sort_order", "id")
        if not include_disabled:
            queryset = queryset.filter(is_enabled=True)
        return list(queryset.prefetch_related("cards"))

    @staticmethod
    def get(method_id: int) -> PaymentMethod | None:
        try:
            return PaymentMethod.objects.prefetch_related("cards").get(pk=method_id)
        except PaymentMethod.DoesNotExist:
            return None

    @staticmethod
    def create(
        *,
        name: str,
        kind: str,
        config=None,
        metadata=None,
        sort_order: int = 0,
        updated_by: str = "",
    ) -> PaymentMethod:
        "Create a payment method."
        if kind not in dict(PaymentMethod.METHOD_TYPES):
            raise PaymentMethodError(f"نوع تابع‌به‌تابع معتبر نیست: {kind}")
        return PaymentMethod.objects.create(
            name=str(name)[:64],
            type=kind,
            config=config or {},
            metadata=metadata or {},
            sort_order=int(sort_order),
            updated_by=_operator_label(updated_by),
        )

    @staticmethod
    def update(
        method_id: int,
        *,
        name=None,
        kind=None,
        config=None,
        metadata=None,
        sort_order=None,
        enabled=None,
        updated_by: str = "",
    ) -> PaymentMethod | None:
        "Update a payment method. Returns the updated row or ``None``."
        method = PaymentMethodService.get(method_id)
        if method is None:
            return None
        if name is not None:
            method.name = str(name)[:64]
        if kind is not None:
            if kind not in dict(PaymentMethod.METHOD_TYPES):
                raise PaymentMethodError(f"نوع تابع‌به‌تابع معتبر نیست: {kind}")
            method.type = kind
        if config is not None:
            method.config = config
        if metadata is not None:
            method.metadata = metadata
        if sort_order is not None:
            method.sort_order = int(sort_order)
        if enabled is not None:
            method.is_enabled = bool(enabled)
        method.updated_by = _operator_label(updated_by)
        method.save(
            update_fields=[
                "name",
                "type",
                "config",
                "metadata",
                "sort_order",
                "is_enabled",
                "updated_by",
                "updated_at",
            ]
        )
        return method

    @staticmethod
    def enable(method_id: int, *, updated_by: str = "") -> bool:
        method = PaymentMethodService.get(method_id)
        if method is None:
            return False
        method.is_enabled = True
        method.updated_by = _operator_label(updated_by)
        method.save(update_fields=["is_enabled", "updated_by", "updated_at"])
        return True

    @staticmethod
    def disable(method_id: int, *, updated_by: str = "") -> bool:
        method = PaymentMethodService.get(method_id)
        if method is None:
            return False
        method.is_enabled = False
        method.updated_by = _operator_label(updated_by)
        method.save(update_fields=["is_enabled", "updated_by", "updated_at"])
        return True

    @staticmethod
    def archive(method_id: int, *, updated_by: str = "") -> bool:
        "Deactivate a method (archive = hide from customers, keep history)."
        return PaymentMethodService.disable(method_id, updated_by=updated_by)

    @staticmethod
    def reorder(method_id: int, *, position: int, updated_by: str = "") -> bool:
        "Move a method to ``position`` among its peers."
        methods = PaymentMethod.objects.filter(is_enabled=True).order_by("sort_order", "id")
        for index, method in enumerate(methods, start=1):
            if method.pk == method_id:
                method.sort_order = index
                method.updated_by = _operator_label(updated_by)
                method.save(update_fields=["sort_order", "updated_by", "updated_at"])
                return True
        return False


class CardService:
    "CRUD + availability for the cards under a Card-to-Card method."

    @staticmethod
    def list_all(method_id: int, include_disabled: bool = False) -> list[Card]:
        queryset = Card.objects.filter(payment_method_id=method_id)
        if not include_disabled:
            queryset = queryset.filter(is_active=True)
        return list(queryset.order_by("sort_order", "id"))

    @staticmethod
    def get(card_id: int) -> Card | None:
        try:
            return Card.objects.get(pk=card_id)
        except Card.DoesNotExist:
            return None

    @staticmethod
    def _card_fields(
        *,
        label=None,
        card_number=None,
        card_holder=None,
        bank_name=None,
        daily_limit=None,
        is_active=None,
        metadata=None,
    ) -> dict:
        fields = {}
        if label is not None:
            fields["label"] = str(label)[:128]
        if card_number is not None:
            fields["card_number"] = str(card_number).strip()[:32]
        if card_holder is not None:
            fields["card_holder"] = str(card_holder)[:128]
        if bank_name is not None:
            fields["bank_name"] = str(bank_name)[:64]
        if daily_limit is not None:
            fields["daily_limit"] = int(daily_limit)
        if is_active is not None:
            fields["is_active"] = bool(is_active)
        if metadata is not None:
            fields["metadata"] = metadata
        return fields

    @staticmethod
    def _validate_number(raw: str) -> str:
        digits = "".join(ch for ch in str(raw) if ch.isdigit())
        if not 13 <= len(digits) <= 19:
            raise CardError("شماره کارت معتبر نیست.")
        return str(raw).strip()[:32]

    @staticmethod
    def create(
        *,
        payment_method_id: int,
        label: str,
        card_number: str,
        card_holder: str,
        bank_name: str = "",
        daily_limit: int = 0,
        metadata: dict | None = None,
        sort_order: int = 0,
        updated_by: str = "",
    ) -> Card:
        method = PaymentMethodService.get(payment_method_id)
        if method is None or method.type != "card_to_card":
            raise CardError("کارت‌ها فقط برای روش کارت به کارت قابل افزودن هستند.")
        number = CardService._validate_number(card_number)
        if int(daily_limit or 0) < 0:
            raise CardError("سقف روزانه نمی‌تواند منفی باشد.")
        return Card.objects.create(
            payment_method_id=payment_method_id,
            label=str(label)[:128],
            card_number=number,
            card_holder=str(card_holder)[:128],
            bank_name=str(bank_name)[:64],
            daily_limit=int(daily_limit or 0),
            metadata=metadata or {},
            sort_order=int(sort_order),
            updated_by=_operator_label(updated_by),
        )

    @staticmethod
    def update(card_id: int, *, updated_by: str = "", **fields) -> Card | None:
        """Update one card; returns the row or ``None`` when missing."""
        card = CardService.get(card_id)
        if card is None:
            return None
        if "card_number" in fields and fields["card_number"] is not None:
            fields["card_number"] = CardService._validate_number(fields["card_number"])
        if "daily_limit" in fields and fields["daily_limit"] is not None:
            if int(fields["daily_limit"]) < 0:
                raise CardError("سقف روزانه نمی‌تواند منفی باشد.")
        clean = CardService._card_fields(
            label=fields.get("label"),
            card_number=fields.get("card_number"),
            card_holder=fields.get("card_holder"),
            bank_name=fields.get("bank_name"),
            daily_limit=fields.get("daily_limit"),
            is_active=fields.get("is_active"),
            metadata=fields.get("metadata"),
        )
        if "sort_order" in fields and fields["sort_order"] is not None:
            clean["sort_order"] = max(0, int(fields["sort_order"]))
        for key, value in clean.items():
            setattr(card, key, value)
        card.updated_by = _operator_label(updated_by)
        card.save()
        return card

    @staticmethod
    def set_active(card_id: int, *, active: bool, updated_by: str = "") -> Card | None:
        """Enable or disable one card; returns the row or ``None``."""
        return CardService.update(card_id, is_active=bool(active), updated_by=updated_by)

    @staticmethod
    def delete(card_id: int) -> bool:
        """Delete a card row; returns ``True`` when a row was removed."""
        card = CardService.get(card_id)
        if card is None:
            return False
        card.delete()
        return True

    @staticmethod
    def reorder(card_id: int, *, position: int) -> bool:
        """Move a card to ``position`` within its own payment method."""
        card = CardService.get(card_id)
        if card is None:
            return False
        peers = list(
            Card.objects.filter(payment_method_id=card.payment_method_id).order_by(
                "sort_order", "id"
            )
        )
        peers = [row for row in peers if row.pk != card.pk]
        position = max(0, min(int(position), len(peers)))
        peers.insert(position, card)
        for index, row in enumerate(peers):
            if row.sort_order != index:
                Card.objects.filter(pk=row.pk).update(sort_order=index)
        return True

    @staticmethod
    def active_card(payment_method_id: int) -> Card | None:
        """Return the first enabled card of a method (display order)."""
        return (
            Card.objects.filter(payment_method_id=payment_method_id, is_active=True)
            .order_by("sort_order", "id")
            .first()
        )


class GatewayService:
    """CRUD + availability for online gateways; secrets stay server-side."""

    @staticmethod
    def list_all(include_disabled: bool = False) -> list[Gateway]:
        """Return gateways in display order."""
        queryset = Gateway.objects.order_by("sort_order", "id")
        if not include_disabled:
            queryset = queryset.filter(is_enabled=True)
        return list(queryset)

    @staticmethod
    def get(gateway_id: int) -> Gateway | None:
        try:
            return Gateway.objects.get(pk=gateway_id)
        except Gateway.DoesNotExist:
            return None

    @staticmethod
    def create(
        *,
        name: str,
        provider: str,
        config: dict | None = None,
        sort_order: int = 0,
        updated_by: str = "",
    ) -> Gateway:
        """Create a gateway row."""
        if provider not in dict(Gateway.PROVIDERS):
            raise GatewayError(f"درگاه معتبر نیست: {provider}")
        return Gateway.objects.create(
            name=str(name).strip()[:40],
            provider=provider,
            config=dict(config or {}),
            sort_order=max(0, int(sort_order)),
            updated_by=_operator_label(updated_by),
        )

    @staticmethod
    def update(gateway_id: int, *, updated_by: str = "", **fields: Any) -> Gateway | None:
        """Update one gateway; ``None`` when missing."""
        gateway = GatewayService.get(gateway_id)
        if gateway is None:
            return None
        if fields.get("name") is not None:
            gateway.name = str(fields["name"]).strip()[:40]
        if fields.get("provider") is not None:
            if fields["provider"] not in dict(Gateway.PROVIDERS):
                raise GatewayError(f"درگاه معتبر نیست: {fields['provider']}")
            gateway.provider = fields["provider"]
        if fields.get("config") is not None:
            if not isinstance(fields["config"], dict):
                raise GatewayError("پیکربندی درگاه باید یک شیء باشد.")
            gateway.config = dict(fields["config"])
        if fields.get("sort_order") is not None:
            gateway.sort_order = max(0, int(fields["sort_order"]))
        if fields.get("enabled") is not None:
            gateway.is_enabled = bool(fields["enabled"])
        if fields.get("status") is not None:
            if fields["status"] not in dict(Gateway.STATUSES):
                raise GatewayError(f"وضعیت درگاه معتبر نیست: {fields['status']}")
            gateway.status = fields["status"]
        gateway.updated_by = _operator_label(updated_by)
        gateway.save()
        return gateway

    @staticmethod
    def set_enabled(gateway_id: int, *, enabled: bool, updated_by: str = "") -> bool:
        """Enable or disable one gateway; ``False`` when missing."""
        return (
            GatewayService.update(gateway_id, enabled=bool(enabled), updated_by=updated_by)
            is not None
        )

    @staticmethod
    def delete(gateway_id: int) -> bool:
        """Delete a gateway row; ``True`` when a row was removed."""
        gateway = GatewayService.get(gateway_id)
        if gateway is None:
            return False
        gateway.delete()
        return True

    @staticmethod
    def masked_config(gateway: Gateway) -> dict:
        """Return the browser-safe config (secrets masked, never raw)."""
        config = dict(gateway.config or {})
        return {
            key: ("•••" if key in GATEWAY_SECRET_KEYS and config.get(key) else config.get(key))
            for key in GATEWAY_OPERATIONAL_KEYS
            if key in config
        }


class OrderService:
    """Availability-checked orders; disabled catalog is unpurchasable."""

    @staticmethod
    def get(order_id: int) -> Order | None:
        try:
            return Order.objects.select_related("product", "plan", "payment_method").get(
                pk=order_id
            )
        except Order.DoesNotExist:
            return None

    @staticmethod
    def _resolve_plan(plan_id: int | None):  # type: ignore[no-untyped-def]
        if plan_id is None:
            return None
        from apps.subscriptions.models import Plan

        try:
            return Plan.objects.select_related("product").get(pk=plan_id)
        except Plan.DoesNotExist:
            return None

    @staticmethod
    def check_availability(*, plan_id: int | None = None, method_id: int | None = None) -> None:
        """Reject disabled catalog server-side (never trust the client)."""
        if plan_id is not None:
            plan = OrderService._resolve_plan(plan_id)
            if plan is None:
                raise PurchasePaymentError("پلن مورد نظر یافت نشد.")
            if not plan.is_active:
                raise PurchasePaymentError("این پلن در حال حاضر غیرفعال است.")
            product = getattr(plan, "product", None)
            if product is not None and not product.is_active:
                raise PurchasePaymentError("این محصول در حال حاضر غیرفعال است.")
        if method_id is not None:
            method = PaymentMethodService.get(method_id)
            if method is None:
                raise PurchasePaymentError("روش پرداخت یافت نشد.")
            if not method.is_enabled:
                raise PurchasePaymentError("این روش پرداخت در حال حاضر غیرفعال است.")

    @staticmethod
    @transaction.atomic
    def create(
        *,
        user_id: str,
        platform: str,
        product_id: int,
        plan_id: int | None = None,
        payment_method_id: int | None = None,
        amount: int,
        currency: str = "IRR",
        idempotency_key: str = "",
    ) -> Order:
        """Create an order after re-checking every availability toggle."""
        from apps.payments.models import Product

        OrderService.check_availability(plan_id=plan_id, method_id=payment_method_id)
        try:
            product = Product.objects.get(pk=product_id)
        except Product.DoesNotExist:
            raise PurchasePaymentError("محصول مورد نظر یافت نشد.") from None
        if not product.is_active:
            raise PurchasePaymentError("این محصول در حال حاضر غیرفعال است.")
        plan = OrderService._resolve_plan(plan_id) if plan_id is not None else None
        if plan is not None and getattr(plan, "product_id", None) not in (None, product.pk):
            raise PurchasePaymentError("پلن انتخاب‌شده متعلق به این محصول نیست.")
        return Order.objects.create(
            user_id=str(user_id),
            platform=str(platform or "telegram"),
            product=product,
            plan=plan,
            payment_method_id=payment_method_id,
            amount=int(amount),
            currency=str(currency or "IRR")[:10],
            idempotency_key=str(idempotency_key or "")[:128],
        )

    @staticmethod
    def complete(order_id: int) -> Order | None:
        """Mark an order completed; ``None`` when missing."""
        order = OrderService.get(order_id)
        if order is None:
            return None
        order.status = OrderStatus.COMPLETED
        order.save(update_fields=["status", "updated_at"])
        return order

    @staticmethod
    def fail(order_id: int, *, status: str = OrderStatus.FAILED) -> Order | None:
        """Mark an order failed/cancelled/expired; ``None`` when missing."""
        order = OrderService.get(order_id)
        if order is None:
            return None
        order.status = status
        order.save(update_fields=["status", "updated_at"])
        return order


class PurchasePaymentService:
    """Money state with idempotent approve/reject and order fulfillment."""

    @staticmethod
    def get(payment_id: int) -> PurchasePayment | None:
        try:
            return PurchasePayment.objects.select_related("order", "payment_method").get(
                pk=payment_id
            )
        except PurchasePayment.DoesNotExist:
            return None

    @staticmethod
    def get_by_key(idempotency_key: str) -> PurchasePayment | None:
        """Return the payment for a key (duplicate callbacks/clicks)."""
        if not str(idempotency_key or "").strip():
            return None
        return PurchasePayment.objects.filter(idempotency_key=str(idempotency_key)).first()

    @staticmethod
    @transaction.atomic
    def create(
        *,
        order_id: int,
        user_id: str,
        platform: str,
        amount: int,
        payment_method_id: int | None = None,
        currency: str = "IRR",
        idempotency_key: str = "",
    ) -> PurchasePayment:
        """Create the money row for an order (idempotent on the key)."""
        key = str(idempotency_key or "").strip()[:128]
        if key:
            existing = PurchasePaymentService.get_by_key(key)
            if existing is not None:
                return existing
        order = OrderService.get(order_id)
        if order is None:
            raise PurchasePaymentError("سفارش یافت نشد.")
        OrderService.check_availability(
            plan_id=getattr(order, "plan_id", None),
            method_id=payment_method_id or getattr(order, "payment_method_id", None),
        )
        return PurchasePayment.objects.create(
            order=order,
            user_id=str(user_id),
            platform=str(platform or "telegram"),
            amount=int(amount),
            currency=str(currency or "IRR")[:10],
            payment_method_id=payment_method_id or getattr(order, "payment_method_id", None),
            idempotency_key=key,
        )

    @staticmethod
    def mark_awaiting_receipt(payment_id: int) -> PurchasePayment | None:
        """Customer transferred; they must now upload the receipt."""
        payment = PurchasePaymentService.get(payment_id)
        if payment is None or payment.status != PaymentStatus.PENDING:
            return payment
        payment.status = PaymentStatus.AWAITING_RECEIPT
        payment.save(update_fields=["status", "updated_at"])
        return payment

    @staticmethod
    def attach_receipt(payment_id: int, *, filename: str, data: bytes) -> PurchasePayment:
        """Attach a receipt image; moves the row into admin review."""
        from django.core.files.base import ContentFile

        payment = PurchasePaymentService.get(payment_id)
        if payment is None:
            raise PurchasePaymentError("پرداخت یافت نشد.")
        if payment.status not in {PaymentStatus.PENDING, PaymentStatus.AWAITING_RECEIPT}:
            raise PurchasePaymentError("این پرداخت قابل بررسی نیست.")
        if len(data or b"") > 10 * 1024 * 1024:
            raise PurchasePaymentError("حجم تصویر رسید بیش از حد مجاز است.")
        payment.receipt_image.save(filename or "receipt.jpg", ContentFile(data or b""))
        payment.status = PaymentStatus.UNDER_REVIEW
        payment.save(update_fields=["receipt_image", "status", "updated_at"])
        return payment

    @staticmethod
    @transaction.atomic
    def approve(payment_id: int, *, reviewer: str = "", note: str = "") -> PurchasePayment | None:
        """Approve exactly once (atomic guard); fulfills the order."""
        flipped = PurchasePayment.objects.filter(
            pk=payment_id,
            status__in=[PaymentStatus.PENDING, PaymentStatus.AWAITING_RECEIPT],
        ).update(status=PaymentStatus.APPROVED)
        payment = PurchasePaymentService.get(payment_id)
        if payment is None:
            return None
        if not flipped:
            return payment
        now = timezone.now()
        PurchasePayment.objects.filter(pk=payment.pk).update(
            reviewed_by=str(reviewer)[:191],
            admin_note=str(note or "")[:500],
            reviewed_at=now,
            paid_at=now,
        )
        payment.refresh_from_db()
        OrderService.complete(payment.order_id)
        PurchasePaymentService._fulfill(payment)
        return payment

    @staticmethod
    @transaction.atomic
    def reject(payment_id: int, *, reviewer: str = "", reason: str = "") -> PurchasePayment | None:
        """Reject exactly once (atomic guard); the customer may retry fresh."""
        flipped = PurchasePayment.objects.filter(
            pk=payment_id,
            status__in=[
                PaymentStatus.PENDING,
                PaymentStatus.AWAITING_RECEIPT,
                PaymentStatus.UNDER_REVIEW,
            ],
        ).update(status=PaymentStatus.REJECTED)
        payment = PurchasePaymentService.get(payment_id)
        if payment is None:
            return None
        if not flipped:
            return payment
        PurchasePayment.objects.filter(pk=payment.pk).update(
            reviewed_by=str(reviewer)[:191],
            admin_note=str(reason or "")[:500],
            reviewed_at=timezone.now(),
        )
        payment.refresh_from_db()
        OrderService.fail(payment.order_id, status=OrderStatus.REJECTED)
        return payment

    @staticmethod
    def expire_stale(*, older_than_seconds: int = CARD_RECEIPT_TIMEOUT_SECONDS) -> int:
        """Expire pending/awaiting-receipt rows past the card window."""
        cutoff = timezone.now() - timezone.timedelta(seconds=int(older_than_seconds))
        return PurchasePayment.objects.filter(
            status__in=[PaymentStatus.PENDING, PaymentStatus.AWAITING_RECEIPT],
            created_at__lt=cutoff,
        ).update(status=PaymentStatus.EXPIRED, expired_at=timezone.now())

    @staticmethod
    def _fulfill(payment: PurchasePayment) -> None:
        """Activate the bought plan exactly once (replays are safe)."""
        from apps.subscriptions.services import SubscriptionService

        order = OrderService.get(payment.order_id)
        plan = getattr(order, "plan", None) if order else None
        if plan is None:
            return
        SubscriptionService.activate(
            user_id=payment.user_id,
            plan=plan,
            platform=payment.platform,
            source="purchase",
        )


class TopUpService:
    """Business logic for manual card-to-card top-ups with admin approval."""

    MAX_TOPUP_AMOUNT = 1_000_000_000
    MIN_TOPUP_AMOUNT = 10_000
    CURRENCY = "IRR"

    @staticmethod
    def create_request(*, user_id: str, platform: str, amount: int, currency: str, card_id: int, receipt_image=None) -> 'TopUp':
        from apps.payments.models import TopUp, CardInfo
        if amount < TopUpService.MIN_TOPUP_AMOUNT or amount > TopUpService.MAX_TOPUP_AMOUNT:
            raise TopUpError(f"مبلغ مجاز بین {TopUpService.MIN_TOPUP_AMOUNT:,} و {TopUpService.MAX_TOPUP_AMOUNT:,} ریال است.")
        if currency != TopUpService.CURRENCY:
            raise TopUpError(f"دستور واحد رضایت مەنسوب است: {TopUpService.CURRENCY}.")
        card = CardService.get(card_id)
        if card is None or card.status != CardInfo.Status.ACTIVE:
            raise TopUpError("کارت انتخاب‌شده فعال نیست.")
        return TopUp.objects.create(
            user_id=str(user_id), platform=platform, username="", amount=amount,
            currency=currency, method="card", status="pending", card_id=card_id,
            receipt_image=receipt_image,
        )

    @staticmethod
    def approve_request(*, topup_id: int, admin_id: str, admin_note: str = "") -> bool:
        from apps.payments.models import TopUp
        topup = TopUp.objects.filter(pk=topup_id, status="pending").first()
        if topup is None:
            raise TopUpError("درخواست معتبر نیست یا قبلاً پردازش شده است.")
        from apps.wallet.services import WalletService
        from django.db import transaction
        with transaction.atomic():
            topup = TopUp.objects.select_for_update().get(pk=topup_id)
            if topup.status != "pending":
                raise TopUpError("درخواست معتبر نیست یا قبلاً پردازش شده است.")
            try:
                txn = WalletService.deposit(user_id=topup.user_id, amount=topup.amount, platform=topup.platform,
                                            description=f"شارژ دستی کارت به کارت: {admin_note}",
                                            performed_by=admin_id)
            except WalletError as exc:
                raise TopUpError(str(exc)) from exc
            from apps.adminpanel.restrictions import record_action
            record_action(admin_id=admin_id, platform=topup.platform, action="topup_approved",
                          target_id=str(topup.id), reason=admin_note,
                          detail={"amount": topup.amount, "wallet_transaction": txn.id})
            topup.status = "paid"
            topup.reviewed_by = admin_id
            topup.reviewed_at = timezone.now()
            topup.paid_at = timezone.now()
            topup.admin_note = admin_note
            topup.save(update_fields=["status", "reviewed_by", "reviewed_at", "paid_at", "admin_note"])
        try:
            from apps.core.bot_settings import get_user_chat_id
            from apps.platforms.registry import get_connector

            text = f"✅ شارژ کیف پول تایید شد\n💰 مبلغ: {topup.amount:,} ریال"
            chat_id = get_user_chat_id(str(topup.user_id), topup.platform)
            if chat_id:
                get_connector(topup.platform).send_message(chat_id, text)
        except Exception:
            logger.warning("Could not send top-up approval notification for %s", topup_id, exc_info=True)
        return True

    @staticmethod
    def reject_request(*, topup_id: int, admin_id: str, reason: str) -> bool:
        from apps.payments.models import TopUp
        if len(reason) < 3:
            raise TopUpError("دلیل رد باید حداقل ۳ کاراکتر باشد.")
        topup = TopUp.objects.filter(pk=topup_id, status="pending").first()
        if topup is None:
            raise TopUpError("درخواست معتبر نیست یا قبلاً پردازش شده است.")
        from django.db import transaction
        from apps.adminpanel.restrictions import record_action
        with transaction.atomic():
            topup = TopUp.objects.select_for_update().get(pk=topup_id)
            if topup.status != "pending":
                raise TopUpError("درخواست معتبر نیست یا قبلاً پردازش شده است.")
            record_action(admin_id=admin_id, platform=topup.platform, action="topup_rejected",
                          target_id=str(topup.id), reason=reason,
                          detail={"amount": topup.amount})
            topup.status = "rejected"
            topup.reviewed_by = admin_id
            topup.reviewed_at = timezone.now()
            topup.admin_note = reason
            topup.save(update_fields=["status", "reviewed_by", "reviewed_at", "admin_note"])
        try:
            from apps.core.bot_settings import get_user_chat_id
            from apps.platforms.registry import get_connector

            text = f"❌ شارژ کیف پول رد شد\n📋 دلیل: {reason}"
            chat_id = get_user_chat_id(str(topup.user_id), topup.platform)
            if chat_id:
                get_connector(topup.platform).send_message(chat_id, text)
        except Exception:
            logger.warning("Could not send top-up rejection notification for %s", topup_id, exc_info=True)
        return True

    @staticmethod
    def get_request(*, topup_id: int) -> 'TopUp | None':
        from apps.payments.models import TopUp
        return TopUp.objects.filter(pk=topup_id).first()

    @staticmethod
    def get_user_requests(*, user_id: str, platform: str, limit: int = 20) -> list['TopUp']:
        from apps.payments.models import TopUp
        return list(TopUp.objects.filter(user_id=str(user_id), platform=platform).order_by("-created_at")[:limit])

    @staticmethod
    def get_approved_by_admin(*, admin_id: str, platform: str, limit: int = 20) -> list['TopUp']:
        from apps.payments.models import TopUp
        return list(TopUp.objects.filter(reviewed_by=str(admin_id), platform=platform, status="paid").order_by("-created_at")[:limit])

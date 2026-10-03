"""Iranian payment gateways: ZarinPal and IDPay.

Both are plain HTTP JSON APIs, so both are wrapped behind the same two
methods:

* :meth:`Gateway.request_payment` — create the payment and hand back the
  ``authority`` plus the URL the browser is sent to;
* :meth:`Gateway.verify` — ask the gateway whether the money actually moved.

**Verification always happens server-side.** The browser redirect only tells
us *which* payment to ask about (``Authority`` / ``id``); the verdict comes
from the gateway's own ``verify`` call, which also returns the reference id we
store with the transaction.

Configuration (see ``.env.example``)::

    PAYMENT_GATEWAY=zarinpal|idpay|      # empty → card-to-card only
    ZARINPAL_MERCHANT_ID=…
    IDPAY_API_KEY=…
    PAYMENT_SANDBOX=true                 # shared with the Bale wallet flow

Those environment variables are the **fallback**: the SuperAdmin can switch
the gateway and its credentials live from the Mini App
(:mod:`apps.core.system_config`), and an explicit database row wins over the
environment — no ``.env`` edit, no restart.

Amounts are in **rials**, the unit used by ``Plan.price`` and
``Wallet.balance``; both gateways bill in rials by default.
"""

from __future__ import annotations

import logging

import requests

from apps.core import system_config

logger = logging.getLogger(__name__)

#: Request timeout — a hanging gateway must not stall the webhook.
TIMEOUT = 15

#: Sandbox hosts (``PAYMENT_SANDBOX`` on, the default for a fresh install).
ZARINPAL_SANDBOX_API = "https://sandbox.zarinpal.com/pg/v4"
ZARINPAL_API = "https://api.zarinpal.com/pg/v4"
ZARINPAL_SANDBOX_PAY = "https://sandbox.zarinpal.com/pg/StartPay/"
ZARINPAL_PAY = "https://www.zarinpal.com/pg/StartPay/"
IDPAY_API = "https://api.idpay.ir/v1"

#: Codes both gateways use for "paid" and "already verified".
OK_CODES = (100, 101)


class GatewayError(Exception):
    """Raised when a gateway request cannot be completed."""


def _sandbox() -> bool:
    """Return whether gateways should run against their sandbox endpoints.

    The live ``payment_gateway`` section wins when it exists, otherwise the
    ``PAYMENT_SANDBOX`` environment variable (default: sandbox on).
    """
    return bool(system_config.gateway_settings()["sandbox"])


def _post_json(url: str, *, payload: dict, headers: dict | None = None) -> dict:
    """POST JSON and return the decoded body.

    Args:
        url: Endpoint.
        payload: JSON body.
        headers: Extra headers (gateway API keys live here).

    Returns:
        The decoded response body.

    Raises:
        GatewayError: On transport failure or a non-JSON answer.
    """
    try:
        response = requests.post(url, json=payload, headers=headers or {}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise GatewayError(f"درگاه پرداخت در دسترس نیست: {exc}") from exc
    try:
        body = response.json()
    except ValueError as exc:
        raise GatewayError(f"درگاه پرداخت پاسخ نامفهوم داد (HTTP {response.status_code}).") from exc
    if not isinstance(body, dict):
        raise GatewayError("درگاه پرداخت پاسخ نامفهوم داد.")
    return body


class Gateway:
    """Common interface of the supported gateways."""

    #: Machine name (``zarinpal`` / ``idpay``), also the ``method`` stored on a row.
    name = ""
    #: Persian label shown in the Mini App.
    label = ""

    def request_payment(
        self, *, amount: int, callback_url: str, description: str, order_id: str
    ) -> tuple[str, str]:
        """Create a payment.

        Args:
            amount: Amount in rials.
            callback_url: Absolute URL the gateway redirects back to.
            description: Human readable payment description.
            order_id: Our own id for the payment.

        Returns:
            ``(authority, start_url)``.

        Raises:
            GatewayError: When the gateway refuses or errors.
        """
        raise NotImplementedError

    def verify(self, *, amount: int, authority: str, order_id: str = "") -> tuple[bool, str, str]:
        """Ask the gateway whether the payment really happened.

        Args:
            amount: Amount in rials — must match the request exactly.
            authority: The ``authority``/payment id from the request.
            order_id: Our own id for the payment (IDPay requires it).

        Returns:
            ``(paid, gateway_ref, message)``.
        """
        raise NotImplementedError


class ZarinPalGateway(Gateway):
    """ZarinPal v4 REST API (``request.json`` / ``verify.json``)."""

    name = "zarinpal"
    label = "زرین‌پال"

    @staticmethod
    def _base() -> str:
        return ZARINPAL_SANDBOX_API if _sandbox() else ZARINPAL_API

    @staticmethod
    def _merchant() -> str:
        return str(system_config.gateway_settings()["merchant_id"])

    def request_payment(
        self, *, amount: int, callback_url: str, description: str, order_id: str
    ) -> tuple[str, str]:
        """Create a ZarinPal payment.

        Args:
            amount: Amount in rials.
            callback_url: Redirect target.
            description: Payment description shown to the payer.
            order_id: Our id (kept out of the API — ZarinPal only knows the
                authority, so ``description`` carries ours).

        Returns:
            ``(authority, start_url)``.

        Raises:
            GatewayError: Without a merchant id, or when ZarinPal refuses.
        """
        merchant = self._merchant()
        if not merchant:
            raise GatewayError("ZARINPAL_MERCHANT_ID تنظیم نشده است.")
        body = _post_json(
            f"{self._base()}/request.json",
            payload={
                "merchant_id": merchant,
                "amount": int(amount),
                "callback_url": callback_url,
                "description": f"{description} (#{order_id})"[:100],
                "currency": "IRR",
            },
        )
        data = body.get("data") or {}
        authority = str(data.get("authority") or "")
        if not authority:
            errors = body.get("errors") or {}
            raise GatewayError(
                f"درخواست پرداخت رد شد: {errors.get('message') or errors.get('code') or 'خطای ناشناخته'}"
            )
        start = str(data.get("start_url") or "")
        if not start:
            start = (ZARINPAL_SANDBOX_PAY if _sandbox() else ZARINPAL_PAY) + authority
        return authority, start

    def verify(self, *, amount: int, authority: str, order_id: str = "") -> tuple[bool, str, str]:
        """Verify a ZarinPal payment server-side.

        Args:
            amount: Amount in rials (must match the request).
            authority: The authority from the redirect.
            order_id: Unused — ZarinPal keys on the authority.

        Returns:
            ``(paid, ref_id, message)``. Code ``101`` means "verified earlier",
            which still counts as paid: a replayed callback must not lose the money.
        """
        merchant = self._merchant()
        if not merchant:
            return False, "", "ZARINPAL_MERCHANT_ID تنظیم نشده است."
        body = _post_json(
            f"{self._base()}/verify.json",
            payload={"merchant_id": merchant, "amount": int(amount), "authority": authority},
        )
        data = body.get("data") or {}
        code = data.get("code")
        if code in OK_CODES:
            return True, str(data.get("ref_id") or ""), str(data.get("message") or "پرداخت موفق")
        errors = body.get("errors") or {}
        return (
            False,
            "",
            str(
                errors.get("message")
                or errors.get("code")
                or data.get("message")
                or "پرداخت ناموفق"
            ),
        )


class IDPayGateway(Gateway):
    """IDPay v1 REST API (``/payment`` + ``/payment/verify``)."""

    name = "idpay"
    label = "آیدی‌پی"

    @staticmethod
    def _key() -> str:
        return str(system_config.gateway_settings()["api_key"])

    @property
    def _headers(self) -> dict:
        headers = {"X-API-KEY": self._key(), "Content-Type": "application/json"}
        if _sandbox():
            headers["X-SANDBOX"] = "1"
        return headers

    def request_payment(
        self, *, amount: int, callback_url: str, description: str, order_id: str
    ) -> tuple[str, str]:
        """Create an IDPay payment.

        Args:
            amount: Amount in rials.
            callback_url: Redirect target.
            description: Unused — IDPay has no description field.
            order_id: Our id, echoed back on the redirect.

        Returns:
            ``(payment id, hosted payment url)``.

        Raises:
            GatewayError: Without an API key, or when IDPay refuses.
        """
        if not self._key():
            raise GatewayError("IDPAY_API_KEY تنظیم نشده است.")
        body = _post_json(
            f"{IDPAY_API}/payment",
            payload={
                "order_id": order_id,
                "amount": int(amount),
                "callback": callback_url,
            },
            headers=self._headers,
        )
        payment_id = str(body.get("id") or "")
        link = str(body.get("link") or "")
        if not payment_id or not link:
            raise GatewayError(
                f"درخواست پرداخت رد شد: {body.get('error_message') or body.get('error_code') or 'خطای ناشناخته'}"
            )
        return payment_id, link

    def verify(self, *, amount: int, authority: str, order_id: str = "") -> tuple[bool, str, str]:
        """Verify an IDPay payment server-side.

        Args:
            amount: Amount in rials (unused — IDPay verifies its own record).
            authority: The payment id from the redirect.
            order_id: Our id, required by IDPay's verify endpoint.

        Returns:
            ``(paid, track_id, message)``.
        """
        if not self._key():
            return False, "", "IDPAY_API_KEY تنظیم نشده است."
        body = _post_json(
            f"{IDPAY_API}/payment/verify",
            payload={"id": authority, "order_id": order_id},
            headers=self._headers,
        )
        status = body.get("status")
        if status in OK_CODES:
            return True, str(body.get("track_id") or ""), str(body.get("track_id") or "پرداخت موفق")
        return (
            False,
            "",
            str(body.get("error_message") or body.get("error_code") or f"کد {status}"),
        )


#: name → implementation.
GATEWAYS: dict[str, type[Gateway]] = {
    ZarinPalGateway.name: ZarinPalGateway,
    IDPayGateway.name: IDPayGateway,
}


def configured_gateway_name() -> str:
    """Return the gateway the operator asked for (``""`` when none).

    Returns:
        ``zarinpal`` / ``idpay`` when selected **and** its key is present,
        otherwise an empty string — an unconfigured gateway must degrade to
        card-to-card instead of failing on the payment button. The database
        section (SuperAdmin panel) wins over the environment.
    """
    settings = system_config.gateway_settings()
    wanted = str(settings["gateway"]).strip().lower()
    if wanted not in GATEWAYS:
        return ""
    if wanted == ZarinPalGateway.name and not str(settings["merchant_id"]).strip():
        return ""
    if wanted == IDPayGateway.name and not str(settings["api_key"]).strip():
        return ""
    return wanted


def get_gateway() -> Gateway | None:
    """Return the active gateway, or ``None`` when only card-to-card is on.

    Returns:
        A configured :class:`Gateway` instance, else ``None``.
    """
    name = configured_gateway_name()
    if not name:
        return None
    return GATEWAYS[name]()


__all__ = [
    "GATEWAYS",
    "Gateway",
    "GatewayError",
    "IDPayGateway",
    "ZarinPalGateway",
    "configured_gateway_name",
    "get_gateway",
]

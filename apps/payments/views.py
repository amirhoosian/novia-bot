"""HTTP endpoints for the payment gateways.

Only one endpoint lives here: the URL a gateway redirects the payer's
browser to after the payment attempt (``Authority``/``Status`` for
ZarinPal, ``id``/``status`` for IDPay).

The redirect carries **no trust**: it only says *which* top-up to ask
about. :meth:`apps.payments.topup.TopUpService.complete_gateway` then calls
the gateway's own ``verify`` endpoint, and the wallet is credited only if the
gateway confirms the money moved. Credits are idempotent, so a user who
refreshes (or a gateway that redirects twice) credits the wallet once.
"""

from __future__ import annotations

import logging

from django.http import HttpResponseRedirect
from rest_framework import permissions
from rest_framework.views import APIView

from .models import TopUp, TopUpMethod
from .topup import TopUpError, TopUpService

logger = logging.getLogger(__name__)

#: Where the payer lands after verification (fragment included).
LANDING = "/webapp/#/topup"


class TopUpGatewayCallbackView(APIView):
    """Settle a gateway payment on the redirect back from the bank."""

    permission_classes = [permissions.AllowAny]
    #: The gateway redirects a plain browser — there is no session to auth.
    authentication_classes: list = []

    @staticmethod
    def _landing(result: str) -> HttpResponseRedirect:
        """Build the redirect back into the Mini App.

        Args:
            result: ``success`` / ``failed`` / ``unknown``.

        Returns:
            A redirect to ``/webapp/#/topup?result=…``.
        """
        return HttpResponseRedirect(f"{LANDING}?result={result}")

    def get(self, request, *args, **kwargs):
        """Handle the gateway's redirect.

        Returns:
            A redirect to the top-up screen carrying ``result=success`` when
            the gateway verified the payment, ``result=failed`` otherwise —
            never an error page, because the payer is a stranger to this
            endpoint (their browser, not our API, is calling it).
        """
        params = request.query_params
        authority = str(
            params.get("Authority")
            or params.get("authority")
            or params.get("id")
            or params.get("payment_id")
            or ""
        ).strip()
        if not authority:
            logger.info("Gateway callback without a payment id")
            return self._landing("unknown")

        topup = TopUp.objects.filter(authority=authority[:64]).first()
        if topup is None or topup.method == TopUpMethod.CARD:
            logger.warning("Gateway callback for an unknown payment: %s", authority[:64])
            return self._landing("unknown")

        try:
            _, credited = TopUpService.complete_gateway(topup=topup)
        except TopUpError as exc:
            logger.info("Top-up %s not verified: %s", topup.pk, exc)
            return self._landing("failed")
        except Exception:  # pragma: no cover - defensive: never 500 the redirect
            logger.exception("Top-up %s could not be settled", topup.pk)
            return self._landing("failed")

        if not credited:
            logger.info("Top-up %s was already settled (replayed callback)", topup.pk)
        return self._landing("success")


__all__ = ["TopUpGatewayCallbackView"]

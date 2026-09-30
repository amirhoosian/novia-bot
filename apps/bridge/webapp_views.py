"""The Telegram Mini App page and the signed ``initData`` verification API.

The page is served from this host (no purchased domain needed — a
``*.nip.io`` hostname with a real certificate is enough). The browser never
gets to assert who the user is: it POSTs Telegram's signed ``initData`` to
:func:`WebAppVerifyView`, which re-computes the HMAC with the bot token and
only then returns any account data.
"""

from __future__ import annotations

import logging
import os

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.bridge.miniapp import MiniAppError, verify_init_data
from apps.core.permissions import is_main_admin

logger = logging.getLogger(__name__)

VERIFY_PATH = "/api/v1/webapp/verify/"


def _user_facts(user_id: str, platform: str = "telegram") -> dict:
    """Collect what we know about a user, for the Mini App panel.

    Args:
        user_id: Platform user id taken from the verified ``initData``.
        platform: Platform name.

    Returns:
        A dict with subscription, wallet and usage figures.
    """
    from apps.chat.models import ChatMessage
    from apps.files.models import UploadedFile
    from apps.payments.models import PaymentRequest, PaymentRequestStatus
    from apps.subscriptions.services import SubscriptionService
    from apps.users.models import UserProfile
    from apps.wallet.services import WalletService

    profile = UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()
    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    requests = PaymentRequest.objects.filter(user_id=str(user_id), platform=platform)

    return {
        "user_id": str(user_id),
        "name": profile.display_name if profile else "",
        "username": profile.username if profile else "",
        "first_seen_at": profile.first_seen_at.isoformat() if profile else "",
        "subscription": subscription.plan.title if subscription and subscription.plan else "",
        "subscription_active": bool(subscription and subscription.is_valid),
        "expires_at": (
            subscription.expires_at.isoformat() if subscription and subscription.expires_at else ""
        ),
        "balance": WalletService.balance_of(user_id=user_id, platform=platform),
        "message_count": ChatMessage.objects.filter(
            platform=platform, platform_user_id=str(user_id)
        ).count(),
        "file_count": UploadedFile.objects.filter(platform=platform, user_id=str(user_id)).count(),
        "purchase_count": requests.filter(status=PaymentRequestStatus.APPROVED).count(),
        "total_paid": sum(r.amount for r in requests.filter(status=PaymentRequestStatus.APPROVED)),
        "is_admin": is_main_admin(str(user_id), platform),
    }


class WebAppVerifyView(APIView):
    """Validate Telegram's ``initData`` and return the account facts."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        """Verify the signature and return the user's data.

        Returns:
            ``200`` with the account facts, or ``403`` when the signature is
            missing or does not match.
        """
        init_data = (request.data or {}).get("init_data") or request.query_params.get(
            "init_data", ""
        )
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        try:
            user = verify_init_data(init_data, token)
        except MiniAppError as exc:
            logger.info("Rejected initData: %s", exc)
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        user_id = str(user.get("id", ""))
        return Response({"ok": True, "user": _user_facts(user_id)})


class WebAppPageView(APIView):
    """Serve the Mini App single-page UI."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Render the page shell (data is fetched from the verify endpoint)."""
        return Response(_PAGE, status=200, content_type="text/html; charset=utf-8")


_PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>نویدیا</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
 body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:20px}
 h1{font-size:19px;margin:0 0 4px}
 .muted{color:#94a3b8;font-size:13px;margin-bottom:16px}
 .card{background:#1e293b;border-radius:14px;padding:14px;margin-bottom:10px}
 .row{display:flex;justify-content:space-between;padding:7px 0;border-bottom:1px solid #334155}
 .row:last-child{border-bottom:0}
 .k{color:#94a3b8}
 .v{font-weight:600}
 .err{background:#7f1d1d;padding:12px;border-radius:12px}
</style>
</head>
<body>
<h1>📊 حساب کاربری نویدیا</h1>
<div class="muted" id="sub">در حال بارگذاری…</div>
<div id="out"></div>
<script>
const tg = window.Telegram.WebApp;
tg.ready(); tg.expand();
const initData = tg.initData || "";
fetch("/api/v1/webapp/verify/", {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify({init_data: initData})
}).then(r => r.json().then(d => ({ok: r.ok, d})))
  .then(({ok, d}) => {
    const out = document.getElementById("out");
    if (!ok) { out.innerHTML = '<div class="err">❌ ' + (d.error || "داده نامعتبر") + "</div>"; return; }
    const u = d.user;
    const rows = [
      ["🆔 شناسه", u.user_id],
      ["👤 نام", u.name || "—"],
      ["🔗 یوزرنیم", u.username ? "@" + u.username : "—"],
      ["📅 عضویت", u.first_seen_at ? new Date(u.first_seen_at).toLocaleDateString("fa") : "—"],
      ["📊 پیام‌ها", u.message_count],
      ["💎 اشتراک", u.subscription || "ندارد"],
      ["📅 انقضا", u.expires_at ? new Date(u.expires_at).toLocaleDateString("fa") : "—"],
      ["💰 موجودی", u.balance.toLocaleString("fa") + " ریال"],
      ["🛒 خرید", u.purchase_count],
      ["💵 مجموع پرداختی", u.total_paid.toLocaleString("fa") + " ریال"],
      ["📄 فایل‌ها", u.file_count]
    ];
    out.innerHTML = rows.map(([k,v]) =>
      '<div class="card"><div class="row"><span class="k">' + k +
      '</span><span class="v">' + v + "</span></div></div>").join("");
    document.getElementById("sub").textContent = "✅ تأیید شده توسط تلگرام";
  })
  .catch(e => { document.getElementById("out").innerHTML =
    '<div class="err">❌ خطای شبکه</div>'; });
</script>
</body>
</html>"""

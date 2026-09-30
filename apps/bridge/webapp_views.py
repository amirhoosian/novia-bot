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

from django.http import HttpResponse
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
            # Keep the rejected payload: when the HMAC does not match, the
            # exact string is the only way to tell which convention Telegram
            # signed (and the app logs are private to this host anyway).
            logger.warning("Rejected initData (%s): %s", exc, init_data)
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        user_id = str(user.get("id", ""))
        return Response({"ok": True, "user": _user_facts(user_id)})


class WebAppPageView(APIView):
    """Serve the Mini App single-page UI."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Render the page shell (data is fetched from the verify endpoint).

        The page is plain HTML, so it leaves DRF untouched: handing
        ``Response`` a string makes ``JSONRenderer`` quote the whole document
        (``"<!doctype html>…"``) and the Browsable API wraps it again — the
        browser then shows JSON instead of the Mini App. ``HttpResponse``
        bypasses content negotiation entirely and keeps ``text/html``.

        Returns:
            The HTML document as a ``text/html`` response.
        """
        return HttpResponse(_PAGE, content_type="text/html; charset=utf-8")


_PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>نویدیا</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Vazirmatn:wght@400;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
 :root{--bg:#0f172a;--fg:#e2e8f0;--muted:#94a3b8;--card:#1e293b;--line:#334155;--accent:#38bdf8;--on-accent:#0f172a;--err:#7f1d1d}
 *{box-sizing:border-box}
 body{font-family:Vazirmatn,system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:20px;min-height:100vh}
 .head{text-align:center;margin-bottom:16px}
 .avatar{width:76px;height:76px;border-radius:50%;background:var(--accent);color:var(--on-accent);font-size:32px;font-weight:700;display:flex;align-items:center;justify-content:center;margin:0 auto 10px;box-shadow:0 6px 18px rgba(0,0,0,.35)}
 .name{font-weight:700;font-size:17px;margin:6px 0 0}
 .muted{color:var(--muted);font-size:13px;margin-top:4px}
 .badge{display:inline-block;background:var(--accent);color:var(--on-accent);border-radius:999px;padding:2px 12px;font-size:12px;font-weight:700;margin-top:8px}
 .card{background:var(--card);border-radius:14px;padding:4px 14px;margin-bottom:10px}
 .row{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
 .row:last-child{border-bottom:0}
 .k{color:var(--muted);white-space:nowrap}
 .v{font-weight:600;text-align:end}
 .spinner{width:36px;height:36px;border:4px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite;margin:26px auto}
 @keyframes spin{to{transform:rotate(360deg)}}
 .err{display:none;background:var(--err);padding:12px 14px;border-radius:12px;margin-bottom:10px}
 .hidden{display:none}
</style>
</head>
<body>
<div class="head">
 <div class="avatar" id="avatar">؟</div>
 <p class="name" id="name">در حال بارگذاری…</p>
 <div class="muted" id="handle">—</div>
 <div class="muted" id="uid">—</div>
 <div class="badge hidden" id="badge">⭐ اشتراک فعال</div>
</div>
<div class="spinner" id="spinner"></div>
<div class="err" id="err"></div>
<div id="out"></div>
<script>
(function () {
  var stub = {ready: function () {}, expand: function () {}, initData: "", initDataUnsafe: {}, themeParams: {}};
  window.Telegram = window.Telegram || {};
  window.Telegram.WebApp = window.Telegram.WebApp || stub;
  var tg = window.Telegram.WebApp;
  window.Telegram.WebApp.ready();
  window.Telegram.WebApp.expand();
  const initData = window.Telegram.WebApp.initData;

  var tp = tg.themeParams || {};
  var root = document.documentElement.style;
  var map = {bg_color: "--bg", text_color: "--fg", hint_color: "--muted",
             button_color: "--accent", button_text_color: "--on-accent",
             section_bg_color: "--card", secondary_bg_color: "--card"};
  Object.keys(map).forEach(function (key) { if (tp[key]) root.setProperty(map[key], tp[key]); });

  function esc(value) {
    return String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, function (ch) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
    });
  }
  function fail(message) {
    document.getElementById("spinner").classList.add("hidden");
    var box = document.getElementById("err");
    box.textContent = message;
    box.style.display = "block";
  }
  function fill(u) {
    document.getElementById("spinner").classList.add("hidden");
    var name = u.name || "کاربر نویدیا";
    document.getElementById("name").textContent = name;
    document.getElementById("handle").textContent = u.username ? "@" + u.username : "بدون یوزرنیم";
    document.getElementById("uid").textContent = "شناسه: " + esc(u.user_id);
    document.getElementById("avatar").textContent = (name.trim().charAt(0) || "?");
    if (u.subscription_active) document.getElementById("badge").classList.remove("hidden");
    var rows = [
      ["💎 اشتراک", u.subscription || "ندارد"],
      ["📅 انقضا", u.expires_at ? new Date(u.expires_at).toLocaleDateString("fa") : "—"],
      ["💰 موجودی", Number(u.balance || 0).toLocaleString("fa") + " ریال"],
      ["📅 عضویت از", u.first_seen_at ? new Date(u.first_seen_at).toLocaleDateString("fa") : "—"],
      ["📊 پیام‌ها", u.message_count],
      ["🛒 خریدها", u.purchase_count],
      ["💵 مجموع پرداختی", Number(u.total_paid || 0).toLocaleString("fa") + " ریال"],
      ["📄 فایل‌ها", u.file_count]
    ];
    document.getElementById("out").innerHTML = rows.map(function (pair) {
      return '<div class="card"><div class="row"><span class="k">' + pair[0] +
             '</span><span class="v">' + esc(pair[1]) + "</span></div></div>";
    }).join("");
  }

  fetch('/api/v1/webapp/verify/', {
    method: 'POST',
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({initData: initData, init_data: initData})
  }).then(function (r) {
    return r.json().then(function (d) { return {ok: r.ok, d: d}; });
  }).then(function (res) {
    if (!res.ok) { fail("❌ " + (res.d.error || "داده نامعتبر")); return; }
    fill(res.d.user || {});
  }).catch(function () {
    fail("❌ خطای شبکه؛ دوباره تلاش کنید.");
  });
})();
</script>
</body>
</html>"""

from django.contrib import admin
from django.urls import include, path

from apps.bridge.views import health_check
from apps.bridge.webapp_views import (
    WebAppConvertView,
    WebAppPageView,
    WebAppStateView,
    WebAppVerifyView,
    webapp_admin_overview,
    webapp_ask,
    webapp_set_role,
    webapp_topup,
    webapp_topup_list,
    webapp_topup_receipt,
    webapp_wallet,
)
from apps.payments.views import TopUpGatewayCallbackView
from config.feature_flags import FEATURE_FLAGS

urlpatterns = [
    path("admin/", admin.site.urls),
    # Tunnel health checks (Pinggy) probe the root path — no auth, no DB.
    # Both spellings are registered so a trailing-slash probe still gets 200.
    path("health", health_check, name="health"),
    path("health/", health_check, name="health-trailing-slash"),
    path("healthz/", health_check, name="healthz"),
    # [DISABLED:JWT_API] /api/v1/accounts/ is unreachable while JWT auth is disabled.
    # Re-enable: FEATURE_JWT_API=true
    *(
        [path("api/v1/accounts/", include("apps.accounts.urls"))]
        if FEATURE_FLAGS["JWT_API"]
        else []
    ),
    # Telegram Mini App. Mounted at the site root so the public URLs are
    # https://<host>/webapp/ and /api/v1/webapp/verify/ (Telegram requires the
    # Mini App URL to be a top-level https origin).
    path("webapp/", WebAppPageView.as_view(), name="webapp"),
    path("api/v1/webapp/verify/", WebAppVerifyView.as_view(), name="webapp-verify"),
    # [DISABLED:WEBAPP] the Mini App's JSON API (dashboard, wallet, tools,
    # admin). Re-enable: FEATURE_WEBAPP=true
    *(
        [
            path("api/v1/webapp/state/", WebAppStateView.as_view(), name="webapp-state"),
            path(
                "api/v1/webapp/tools/convert/",
                WebAppConvertView.as_view(),
                name="webapp-tools-convert",
            ),
            path("api/v1/webapp/wallet/", webapp_wallet, name="webapp-wallet"),
            path("api/v1/webapp/topup/", webapp_topup, name="webapp-topup"),
            path("api/v1/webapp/topup/list/", webapp_topup_list, name="webapp-topup-list"),
            path(
                "api/v1/webapp/topup/receipt/",
                webapp_topup_receipt,
                name="webapp-topup-receipt",
            ),
            path("api/v1/webapp/ask/", webapp_ask, name="webapp-ask"),
            path(
                "api/v1/webapp/admin/overview/",
                webapp_admin_overview,
                name="webapp-admin-overview",
            ),
            path("api/v1/webapp/admin/role/", webapp_set_role, name="webapp-admin-role"),
        ]
        if FEATURE_FLAGS["WEBAPP"]
        else []
    ),
    # Bank redirect target. Registered unconditionally: a payment started
    # before a flag flip must still be able to settle.
    path(
        "api/v1/payments/topup/callback/",
        TopUpGatewayCallbackView.as_view(),
        name="topup-callback",
    ),
    path("api/v1/bridge/", include("apps.bridge.urls")),
]

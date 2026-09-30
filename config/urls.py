from django.contrib import admin
from django.urls import include, path

from apps.bridge.views import health_check
from apps.bridge.webapp_views import WebAppPageView, WebAppVerifyView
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
    path("api/v1/bridge/", include("apps.bridge.urls")),
]

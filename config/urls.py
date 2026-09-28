from django.contrib import admin
from django.urls import include, path

from apps.bridge.views import health_check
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
    path("api/v1/bridge/", include("apps.bridge.urls")),
]

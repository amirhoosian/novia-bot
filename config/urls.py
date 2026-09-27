from django.contrib import admin
from django.urls import include, path

from config.feature_flags import FEATURE_FLAGS

urlpatterns = [
    path("admin/", admin.site.urls),
    # [DISABLED:JWT_API] /api/v1/accounts/ is unreachable while JWT auth is disabled.
    # Re-enable: FEATURE_JWT_API=true
    *(
        [path("api/v1/accounts/", include("apps.accounts.urls"))]
        if FEATURE_FLAGS["JWT_API"]
        else []
    ),
    path("api/v1/bridge/", include("apps.bridge.urls")),
]

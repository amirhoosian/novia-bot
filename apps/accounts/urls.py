from django.urls import path

from config.feature_flags import FEATURE_FLAGS

from . import views as _views

urlpatterns = [
    # [DISABLED:JWT_API] Account endpoints need JWT authentication.
    # Re-enable: FEATURE_JWT_API=true
    *(
        [
            path("register/", _views.RegisterAPIView.as_view(), name="accounts-register"),
            path("login/", _views.LoginAPIView.as_view(), name="accounts-login"),
        ]
        if FEATURE_FLAGS["JWT_API"]
        else []
    ),
    # [DISABLED:MULTI_PLATFORM_LINK] Identity-linking endpoints.
    # Re-enable: FEATURE_MULTI_PLATFORM_LINK=true (also needs JWT_API=true)
    *(
        [
            path(
                "link-tokens/create/",
                _views.LinkTokenCreateAPIView.as_view(),
                name="accounts-link-token-create",
            ),
            path(
                "link-tokens/redeem/",
                _views.LinkTokenRedeemAPIView.as_view(),
                name="accounts-link-token-redeem",
            ),
            path(
                "identities/",
                _views.ExternalIdentityListAPIView.as_view(),
                name="accounts-identities-list",
            ),
        ]
        if FEATURE_FLAGS["MULTI_PLATFORM_LINK"]
        else []
    ),
]

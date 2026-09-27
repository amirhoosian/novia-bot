from django.urls import path

from .views import (
    ExternalIdentityListAPIView,
    LinkTokenCreateAPIView,
    LinkTokenRedeemAPIView,
    LoginAPIView,
    RegisterAPIView,
)

urlpatterns = [
    path("register/", RegisterAPIView.as_view(), name="accounts-register"),
    path("login/", LoginAPIView.as_view(), name="accounts-login"),
    path(
        "link-tokens/create/", LinkTokenCreateAPIView.as_view(), name="accounts-link-token-create"
    ),
    path(
        "link-tokens/redeem/", LinkTokenRedeemAPIView.as_view(), name="accounts-link-token-redeem"
    ),
    path("identities/", ExternalIdentityListAPIView.as_view(), name="accounts-identities-list"),
]

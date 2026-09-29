from django.urls import path

from config.feature_flags import FEATURE_FLAGS

from .views import (
    BaleWebhookAPIView,
    BridgeTransferListAPIView,
    GenericRelayAPIView,
    HealthCheckAPIView,
    MiniAppView,
    RubikaWebhookAPIView,
    TelegramHealthCheckAPIView,
    TelegramWebhookAPIView,
)

urlpatterns = [
    # Health check for webhook infrastructure (load balancer, monitoring).
    path("healthz/", HealthCheckAPIView.as_view(), name="bridge-healthz"),
    # [DISABLED:FILE_TRANSFER] API-triggered file relay. Re-enable: FEATURE_FILE_TRANSFER=true
    *(
        [
            path("relay-file/", GenericRelayAPIView.as_view(), name="bridge-relay-file"),
            path("transfers/", BridgeTransferListAPIView.as_view(), name="bridge-transfers-list"),
        ]
        if FEATURE_FLAGS["FILE_TRANSFER"]
        else []
    ),
    # Always on: the original target platform.
    path("webhooks/bale/", BaleWebhookAPIView.as_view(), name="bridge-webhook-bale"),
    # Telegram is the primary platform from 2026-09.
    path("webhooks/telegram/", TelegramWebhookAPIView.as_view(), name="bridge-webhook-telegram"),
    path("telegram_healthz/", TelegramHealthCheckAPIView.as_view(), name="telegram-healthz"),
    path("mini/", MiniAppView.as_view(), name="mini-app"),
    # [DISABLED:TELEGRAM_RUBIKA] Webhooks for the disabled platforms.
    # Re-enable: FEATURE_TELEGRAM_RUBIKA=true
    *(
        [
            path(
                "webhooks/rubika/",
                RubikaWebhookAPIView.as_view(),
                name="bridge-webhook-rubika",
            ),
        ]
        if FEATURE_FLAGS["TELEGRAM_RUBIKA"]
        else []
    ),
]

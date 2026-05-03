from django.urls import path

from .views import (
    BaleWebhookAPIView,
    BridgeTransferListAPIView,
    GenericRelayAPIView,
    RubikaWebhookAPIView,
    TelegramWebhookAPIView,
)

urlpatterns = [
    path("relay-file/", GenericRelayAPIView.as_view(), name="bridge-relay-file"),
    path("transfers/", BridgeTransferListAPIView.as_view(), name="bridge-transfers-list"),
    path("webhooks/telegram/", TelegramWebhookAPIView.as_view(), name="bridge-webhook-telegram"),
    path("webhooks/bale/", BaleWebhookAPIView.as_view(), name="bridge-webhook-bale"),
    path("webhooks/rubika/", RubikaWebhookAPIView.as_view(), name="bridge-webhook-rubika"),
]

import os
import logging

from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import ExternalIdentity
from .models import BridgeTransfer
from .serializers import GenericRelaySerializer, PlatformWebhookRelaySerializer, BridgeTransferSerializer
from .tasks import process_bridge_transfer
from .utils import check_duplicate_transfer, format_transfer_response
from .commands import handle_command

logger = logging.getLogger(__name__)


class GenericRelayAPIView(APIView):
    """Handle file relay requests from authenticated users."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        """Create a new bridge transfer from API request."""
        serializer = GenericRelaySerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)

        # Check for duplicate transfer
        idempotency_key = serializer.validated_data.get("idempotency_key")
        existing = check_duplicate_transfer(request.user, idempotency_key)
        if existing:
            return Response(
                format_transfer_response(existing, duplicate=True),
                status=status.HTTP_200_OK
            )

        # Create new transfer
        transfer = BridgeTransfer.objects.create(
            user=request.user,
            source_platform=serializer.validated_data["source_platform"],
            target_platform=serializer.validated_data["target_platform"],
            source_file_ref=serializer.validated_data["source_file_ref"],
            target_chat_ref=serializer.validated_data["target_chat_ref"],
            caption=serializer.validated_data.get("caption", ""),
            idempotency_key=idempotency_key,
            trigger_source="api",
        )
        process_bridge_transfer.delay(transfer.id)
        
        return Response(
            format_transfer_response(transfer, queued=True),
            status=status.HTTP_202_ACCEPTED
        )


class BridgeTransferListAPIView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BridgeTransferSerializer

    def get_queryset(self):
        return BridgeTransfer.objects.filter(user=self.request.user).order_by("-created_at")


class BasePlatformWebhookAPIView(APIView):
    """Base class for platform webhook handlers."""
    permission_classes = [permissions.AllowAny]
    source_platform = ""
    secret_env_name = ""

    def _is_authorized(self, request) -> bool:
        """Verify webhook secret."""
        expected = os.getenv(self.secret_env_name, "").strip()
        if not expected:
            return True
        incoming = request.headers.get("X-Webhook-Secret", "").strip()
        return incoming == expected

    def _handle_webhook_text(self, request, chat_id: str, user_id: str, text: str):
        """
        Handle text content from webhook (commands, etc).
        Override in subclasses to add platform-specific behavior.
        """
        if text and text.startswith("/"):
            return handle_command(self.source_platform, chat_id, user_id, text)
        return False

    def post(self, request, *args, **kwargs):
        """Process webhook event."""
        if not self._is_authorized(request):
            return Response(
                {"detail": "Unauthorized webhook request."},
                status=status.HTTP_401_UNAUTHORIZED
            )

        serializer = PlatformWebhookRelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        # Find linked user for this external identity
        identity = ExternalIdentity.objects.filter(
            platform=self.source_platform,
            external_user_id=validated["source_user_id"],
        ).select_related("user").first()
        
        if not identity:
            return Response(
                {"detail": "No linked user found for source identity."},
                status=status.HTTP_404_NOT_FOUND
            )

        # Check for duplicate transfer
        idempotency_key = validated.get("idempotency_key")
        existing = check_duplicate_transfer(identity.user, idempotency_key)
        if existing:
            return Response(
                format_transfer_response(existing, duplicate=True),
                status=status.HTTP_200_OK
            )

        # Create new transfer
        transfer = BridgeTransfer.objects.create(
            user=identity.user,
            source_platform=self.source_platform,
            target_platform=validated["target_platform"],
            source_file_ref=validated["source_file_ref"],
            target_chat_ref=validated["target_chat_ref"],
            caption=validated.get("caption", ""),
            idempotency_key=idempotency_key,
            trigger_source=f"webhook:{self.source_platform}",
        )
        process_bridge_transfer.delay(transfer.id)
        
        return Response(
            format_transfer_response(transfer, queued=True),
            status=status.HTTP_202_ACCEPTED
        )


class TelegramWebhookAPIView(BasePlatformWebhookAPIView):
    source_platform = "telegram"
    secret_env_name = "TELEGRAM_WEBHOOK_SECRET"


class BaleWebhookAPIView(BasePlatformWebhookAPIView):
    """Bale-specific webhook handler with command support."""
    source_platform = "bale"
    secret_env_name = "BALE_WEBHOOK_SECRET"


class RubikaWebhookAPIView(BasePlatformWebhookAPIView):
    source_platform = "rubika"
    secret_env_name = "RUBIKA_WEBHOOK_SECRET"

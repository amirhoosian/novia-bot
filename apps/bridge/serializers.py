from rest_framework import serializers

from apps.accounts.models import ExternalIdentity

from .models import BridgeTransfer


class GenericRelaySerializer(serializers.Serializer):
    source_platform = serializers.CharField(max_length=50)
    target_platform = serializers.CharField(max_length=50)
    source_file_ref = serializers.CharField(max_length=255)
    target_chat_ref = serializers.CharField(max_length=191)
    caption = serializers.CharField(required=False, allow_blank=True, max_length=1024, default="")
    idempotency_key = serializers.CharField(required=False, allow_blank=False, max_length=128)

    def validate(self, attrs):
        source_platform = attrs["source_platform"].strip().lower()
        target_platform = attrs["target_platform"].strip().lower()
        attrs["source_platform"] = source_platform
        attrs["target_platform"] = target_platform

        if source_platform == target_platform:
            raise serializers.ValidationError(
                "source_platform and target_platform must be different."
            )

        user = self.context["request"].user
        if not ExternalIdentity.objects.filter(user=user, platform=source_platform).exists():
            raise serializers.ValidationError(
                f"Your account is not linked to source platform '{source_platform}'."
            )
        if not ExternalIdentity.objects.filter(user=user, platform=target_platform).exists():
            raise serializers.ValidationError(
                f"Your account is not linked to target platform '{target_platform}'."
            )
        return attrs


class PlatformWebhookRelaySerializer(serializers.Serializer):
    source_user_id = serializers.CharField(max_length=191)
    target_platform = serializers.CharField(max_length=50)
    source_file_ref = serializers.CharField(max_length=255)
    target_chat_ref = serializers.CharField(max_length=191)
    caption = serializers.CharField(required=False, allow_blank=True, max_length=1024, default="")
    idempotency_key = serializers.CharField(required=False, allow_blank=False, max_length=128)

    def validate(self, attrs):
        attrs["target_platform"] = attrs["target_platform"].strip().lower()
        return attrs


class BridgeTransferSerializer(serializers.ModelSerializer):
    """Serializer for BridgeTransfer model."""

    class Meta:
        model = BridgeTransfer
        fields = (
            "id",
            "source_platform",
            "target_platform",
            "source_file_ref",
            "target_chat_ref",
            "caption",
            "idempotency_key",
            "trigger_source",
            "status",
            "upstream_response",
            "error_message",
            "created_at",
            "completed_at",
        )
        read_only_fields = fields

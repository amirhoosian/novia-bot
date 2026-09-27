import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import ExternalIdentity, UserLinkToken

User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])
    password_confirm = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "phone_number",
            "first_name",
            "last_name",
            "password",
            "password_confirm",
        )
        read_only_fields = ("id",)

    def validate(self, attrs):
        if not attrs.get("email") and not attrs.get("phone_number"):
            raise serializers.ValidationError("Either email or phone_number must be provided.")
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError({"password_confirm": "Passwords do not match."})
        return attrs

    def create(self, validated_data):
        validated_data.pop("password_confirm")
        return User.objects.create_user(**validated_data)


class EmailOrPhoneTokenObtainPairSerializer(TokenObtainPairSerializer):
    username_field = "login"
    login = serializers.CharField()
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        login = attrs.get("login")
        password = attrs.get("password")

        user = (
            User.objects.filter(email__iexact=login).first()
            or User.objects.filter(phone_number=login).first()
        )
        if not user or not user.check_password(password):
            raise serializers.ValidationError("Invalid credentials.")
        if not user.is_active:
            raise serializers.ValidationError("User account is disabled.")

        refresh = self.get_token(user)
        return {
            "refresh": str(refresh),
            "access": str(refresh.access_token),
            "user_id": user.id,
        }


class ExternalIdentitySerializer(serializers.ModelSerializer):
    class Meta:
        model = ExternalIdentity
        fields = (
            "id",
            "platform",
            "external_user_id",
            "external_username",
            "linked_at",
            "last_seen_at",
        )
        read_only_fields = fields


class LinkTokenCreateSerializer(serializers.Serializer):
    ttl_seconds = serializers.IntegerField(
        required=False, min_value=60, max_value=1800, default=600
    )

    def create(self, validated_data):
        user = self.context["request"].user
        ttl_seconds = validated_data["ttl_seconds"]
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        expires_at = timezone.now() + timedelta(seconds=ttl_seconds)

        UserLinkToken.objects.create(
            user=user,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        return {
            "link_token": raw_token,
            "expires_at": expires_at,
            "ttl_seconds": ttl_seconds,
        }


class LinkTokenRedeemSerializer(serializers.Serializer):
    link_token = serializers.CharField()
    platform = serializers.CharField(max_length=50)
    external_user_id = serializers.CharField(max_length=191)
    external_username = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )

    default_error_messages = {
        "invalid_token": "Invalid link token.",
        "used_token": "This link token has already been used.",
        "expired_token": "This link token has expired.",
        "already_linked_other": "This platform identity is already linked to another user.",
    }

    @transaction.atomic
    def create(self, validated_data):
        raw_token = validated_data["link_token"]
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

        link_token = (
            UserLinkToken.objects.select_for_update()
            .select_related("user")
            .filter(token_hash=token_hash)
            .first()
        )
        if not link_token:
            self.fail("invalid_token")
        if link_token.is_used:
            self.fail("used_token")
        if link_token.is_expired:
            self.fail("expired_token")

        user = link_token.user
        platform = validated_data["platform"].strip().lower()
        external_user_id = validated_data["external_user_id"]
        external_username = validated_data.get("external_username", "")

        existing = ExternalIdentity.objects.filter(
            platform=platform,
            external_user_id=external_user_id,
        ).first()
        if existing and existing.user_id != user.id:
            self.fail("already_linked_other")

        identity, _ = ExternalIdentity.objects.update_or_create(
            user=user,
            platform=platform,
            defaults={
                "external_user_id": external_user_id,
                "external_username": external_username,
            },
        )
        link_token.used_at = timezone.now()
        link_token.save(update_fields=["used_at"])

        return identity

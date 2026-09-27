from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(
        self, email: str | None, phone_number: str | None, password: str, **extra_fields
    ):
        if not email and not phone_number:
            raise ValueError("Either email or phone_number is required.")

        email = self.normalize_email(email) if email else None
        user = self.model(email=email, phone_number=phone_number, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(
        self,
        email: str | None = None,
        phone_number: str | None = None,
        password: str | None = None,
        **extra_fields,
    ):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        if not password:
            raise ValueError("Password is required.")
        return self._create_user(
            email=email, phone_number=phone_number, password=password, **extra_fields
        )

    def create_superuser(
        self,
        email: str | None = None,
        phone_number: str | None = None,
        password: str | None = None,
        **extra_fields,
    ):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        if not password:
            raise ValueError("Password is required.")
        return self._create_user(
            email=email, phone_number=phone_number, password=password, **extra_fields
        )


class User(AbstractBaseUser, PermissionsMixin):
    # [DISABLED:CUSTOM_USER] Kept for schema compatibility only — not used to identify
    # end users in v1 (bot users are addressed by platform + platform_user_id).
    # Re-enable: FEATURE_CUSTOM_USER=true
    email = models.EmailField(unique=True, null=True, blank=True)
    phone_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    first_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, blank=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        db_table = "users"

    def __str__(self) -> str:
        return self.email or self.phone_number or f"user-{self.pk}"


# [DISABLED:MULTI_PLATFORM_LINK] Link-token + identity models are retained (schema), but
# the linking endpoints and /link command are switched off in v1.
# Re-enable: FEATURE_MULTI_PLATFORM_LINK=true
class UserLinkToken(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="link_tokens")
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "user_link_tokens"
        ordering = ("-created_at",)

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_used(self) -> bool:
        return self.used_at is not None


# [DISABLED:MULTI_PLATFORM_LINK] See UserLinkToken above.
class ExternalIdentity(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="external_identities")
    platform = models.CharField(max_length=50)
    external_user_id = models.CharField(max_length=191)
    external_username = models.CharField(max_length=255, blank=True)
    linked_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "external_identities"
        unique_together = (
            ("platform", "external_user_id"),
            ("user", "platform"),
        )
        indexes = [
            models.Index(fields=["user", "platform"]),
        ]

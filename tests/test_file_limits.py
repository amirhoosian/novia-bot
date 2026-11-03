"""Free file access and server-side size enforcement."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.files.limits import (
    SPECIAL_FILE_MAX_BYTES,
    STANDARD_FILE_MAX_BYTES,
    effective_max_file_bytes,
    no_expiry_sentinel,
)
from apps.files.services import FileToolError, check_size
from apps.users.models import UserProfile

pytestmark = pytest.mark.django_db

USER = "7171"
PLATFORM = "telegram"


def _profile(**kwargs) -> UserProfile:
    defaults = {
        "platform": PLATFORM,
        "user_id": USER,
        "username": "filer",
        "is_special": True,
        "special_expires_at": timezone.now() + timedelta(days=30),
        "special_file_expires_at": timezone.now() + timedelta(days=7),
    }
    defaults.update(kwargs)
    return UserProfile.objects.create(**defaults)


class TestElevatedFileAccess:
    """Basic 10 MiB access remains free; elevation only changes the ceiling."""

    def test_standard_limit_is_10_mib(self) -> None:
        assert STANDARD_FILE_MAX_BYTES == 10 * 1024 * 1024
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == STANDARD_FILE_MAX_BYTES

    def test_ordinary_user_has_basic_file_access_without_profile(self) -> None:
        assert effective_max_file_bytes(user_id="ordinary", platform=PLATFORM) == (10 * 1024 * 1024)

    def test_owner_can_configure_the_basic_limit(self) -> None:
        from apps.core import system_config

        system_config.set_limits({"max_file_bytes_free": 12 * 1024 * 1024})
        assert effective_max_file_bytes(user_id="ordinary", platform=PLATFORM) == 12 * 1024 * 1024

    def test_configured_limit_accepts_exact_size_and_rejects_above(self) -> None:
        from apps.core import system_config

        system_config.set_limits({"max_file_bytes_free": 64 * 1024})
        assert check_size(b"x" * (64 * 1024), user_id="ordinary", platform=PLATFORM) == 64 * 1024
        with pytest.raises(FileToolError):
            check_size(b"x" * (64 * 1024 + 1), user_id="ordinary", platform=PLATFORM)

    def test_elevated_limit_is_1_gib_when_active(self) -> None:
        _profile()
        assert SPECIAL_FILE_MAX_BYTES == 1024 * 1024 * 1024
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == SPECIAL_FILE_MAX_BYTES

    def test_expired_elevated_access_falls_back_to_standard(self) -> None:
        _profile(special_file_expires_at=timezone.now() - timedelta(hours=1))
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == STANDARD_FILE_MAX_BYTES

    def test_revoked_elevated_access_falls_back_to_standard(self) -> None:
        _profile(special_file_expires_at=None)
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == STANDARD_FILE_MAX_BYTES

    def test_no_expiry_sentinel_keeps_elevated_access(self) -> None:
        _profile(special_file_expires_at=no_expiry_sentinel())
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == SPECIAL_FILE_MAX_BYTES

    def test_check_size_enforces_explicit_ceiling(self) -> None:
        with pytest.raises(FileToolError) as err:
            check_size(b"x" * 11, max_size=10)
        assert "حجم فایل بیش از حد مجاز است" in str(err.value)
        assert "Maximum allowed file size" in str(err.value)

    def test_check_size_allows_payload_under_elevated_ceiling(self) -> None:
        _profile()
        assert check_size(b"x" * 2048, user_id=USER, platform=PLATFORM) == 2048

    def test_designation_alone_does_not_elevate_without_file_grant(self) -> None:
        _profile(is_special=True, special_file_expires_at=None)
        assert effective_max_file_bytes(user_id=USER, platform=PLATFORM) == STANDARD_FILE_MAX_BYTES

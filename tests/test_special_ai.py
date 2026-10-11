"""Special AI entitlement — authorization and allowance consumption.

Special AI is independent of free/paid quotas: an active entitlement authorizes
the call; a disabled, expired, or exhausted entitlement falls through so valid
free/paid access is preserved. Consumption is enforced in ``record``.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.ai import usage
from apps.ai.models import AIUsage
from apps.ai.services import AIQuotaExceeded, chat
from apps.users.models import UserProfile
from services.ai import AIMessage

pytestmark = pytest.mark.django_db

USER = "6161"
PLATFORM = "telegram"


def _profile(**kwargs) -> UserProfile:
    """Create a Special User profile with optional AI entitlement fields."""
    defaults = {
        "platform": PLATFORM,
        "user_id": USER,
        "username": "special",
        "is_special": True,
        "special_expires_at": timezone.now() + timedelta(days=30),
        "is_special_ai_enabled": True,
        "special_ai_allowance": 500,
        "special_ai_expires_at": timezone.now() + timedelta(days=7),
    }
    defaults.update(kwargs)
    return UserProfile.objects.create(**defaults)


def fake_answer(usage_payload: dict | None = None):
    """Patch the provider with a stub carrying a usage payload."""
    from services.ai import AIResponse

    return patch(
        "services.ai.AIService.chat",
        return_value=AIResponse(
            content="پاسخ",
            model="deepseek-chat",
            usage=usage_payload or {"prompt_tokens": 40, "completion_tokens": 60},
        ),
    )


class TestSpecialAIAuthorization:
    """ensure_quota: Special AI grants access or falls through cleanly."""

    def test_active_special_ai_allows_when_free_quota_is_spent(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 100
        _profile(special_ai_allowance=500)
        AIUsage.objects.create(
            platform=PLATFORM,
            user_id=USER,
            feature="ask",
            model="x",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=100,
        )
        with fake_answer() as provider:
            answer = chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform=PLATFORM,
            )
        assert answer.content == "پاسخ"
        assert provider.call_count == 1
        assert UserProfile.objects.get(user_id=USER).special_ai_allowance == 400

    def test_exhausted_special_ai_falls_through_to_valid_free_access(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 10_000
        _profile(special_ai_allowance=0)
        usage.ensure_quota(user_id=USER, platform=PLATFORM)
        with fake_answer() as provider:
            answer = chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform=PLATFORM,
            )
        assert answer.content == "پاسخ"
        assert provider.call_count == 1

    def test_exhausted_special_ai_and_spent_free_refuses_with_daily_message(
        self, settings
    ) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 50
        _profile(special_ai_allowance=0, is_special_ai_enabled=False)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 50})
        with pytest.raises(AIQuotaExceeded) as err:
            chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform=PLATFORM,
            )
        assert str(err.value) == usage.DAILY_MESSAGE

    def test_expired_special_ai_falls_through_to_free_quota(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 10_000
        _profile(special_ai_expires_at=timezone.now() - timedelta(hours=1))
        usage.ensure_quota(user_id=USER, platform=PLATFORM)

    def test_disabled_special_ai_does_not_bypass_spent_free_quota(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 10
        _profile(is_special_ai_enabled=False, special_ai_allowance=9999)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 10})
        with pytest.raises(AIQuotaExceeded):
            chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform=PLATFORM,
            )

    def test_special_designation_alone_does_not_grant_ai(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 1
        _profile(is_special_ai_enabled=False, special_ai_allowance=0)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 5})
        with pytest.raises(usage.AIQuotaError):
            usage.ensure_quota(user_id=USER, platform=PLATFORM)


class TestSpecialAIConsumption:
    """record: deduct Special AI allowance with concurrency-safe locking."""

    def test_record_deducts_special_ai_allowance(self) -> None:
        profile = _profile(special_ai_allowance=500)
        usage.record(
            user_id=USER,
            platform=PLATFORM,
            usage={"prompt_tokens": 40, "completion_tokens": 60, "total_tokens": 100},
        )
        profile.refresh_from_db()
        assert profile.special_ai_allowance == 400
        assert AIUsage.objects.filter(user_id=USER).count() == 1

    def test_record_clamps_allowance_at_zero(self) -> None:
        profile = _profile(special_ai_allowance=30)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 100})
        profile.refresh_from_db()
        assert profile.special_ai_allowance == 0

    def test_record_does_not_deduct_when_special_ai_inactive(self) -> None:
        profile = _profile(is_special_ai_enabled=False, special_ai_allowance=200)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 50})
        profile.refresh_from_db()
        assert profile.special_ai_allowance == 200

    def test_sequential_records_cannot_drive_balance_negative(self) -> None:
        profile = _profile(special_ai_allowance=150)
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 100})
        usage.record(user_id=USER, platform=PLATFORM, usage={"total_tokens": 100})
        profile.refresh_from_db()
        assert profile.special_ai_allowance == 0

    def test_retry_semantics_match_usage_rows(self) -> None:
        """Each record call writes a usage row and deducts again (no idempotency key)."""
        profile = _profile(special_ai_allowance=300)
        payload = {"total_tokens": 50}
        usage.record(user_id=USER, platform=PLATFORM, usage=payload)
        usage.record(user_id=USER, platform=PLATFORM, usage=payload)
        profile.refresh_from_db()
        assert profile.special_ai_allowance == 200
        assert AIUsage.objects.filter(user_id=USER).count() == 2

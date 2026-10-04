"""AI_QUOTAS — exact token accounting plus daily/monthly tier ceilings.

Boundaries under test:

* **accounting** — every gateway call that carries a user stores its exact
  prompt/completion/total tokens, per feature and per model;
* **limits** — the plan payload wins, a subscriber falls back to the paid
  ceiling and everybody else to the free one;
* **enforcement** — a spent daily/monthly window refuses the call with the
  Persian message, while the owner keeps asking;
* **panel** — ``#/admin``'s Stats section shows the live token metrics;
* **flag** — ``FEATURE_AI_QUOTAS=false`` records nothing and refuses nobody.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from apps.ai import usage
from apps.ai.models import AIUsage
from apps.ai.services import AIQuotaExceeded, chat
from services.ai import AIMessage

pytestmark = pytest.mark.django_db

USER = "5150"


def fake_answer(content: str = "پاسخ", usage_payload: dict | None = None):
    """Patch the provider with a stub carrying a usage payload.

    Args:
        content: The assistant answer.
        usage_payload: Token counts (defaults to a small realistic payload).

    Returns:
        The patcher, so the caller can assert the call count.
    """
    from services.ai import AIResponse

    return patch(
        "services.ai.AIService.chat",
        return_value=AIResponse(
            content=content,
            model="deepseek-chat",
            usage=usage_payload or {"prompt_tokens": 120, "completion_tokens": 80},
        ),
    )


class TestAccounting:
    """Every interaction is recorded with its exact token counts."""

    def test_a_call_stores_prompt_completion_and_total(self) -> None:
        with fake_answer():
            chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform="telegram",
                feature="ask",
            )
        row = AIUsage.objects.get(user_id=USER)
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (120, 80, 200)
        assert row.feature == "ask"
        assert row.model == "deepseek-chat"

    def test_the_feature_and_the_user_travel_with_the_call(self) -> None:
        with fake_answer():
            chat(
                [AIMessage(role="user", content="خلاصه")],
                user_id="77",
                platform="bale",
                feature="summarize",
            )
        row = AIUsage.objects.get(user_id="77")
        assert row.feature == "summarize"
        assert row.platform == "bale"

    def test_an_anonymous_call_is_not_recorded(self) -> None:
        with fake_answer():
            chat([AIMessage(role="user", content="سلام")])
        assert AIUsage.objects.count() == 0

    def test_a_provider_without_usage_still_counts_the_call(self) -> None:
        from services.ai import AIResponse

        silent = AIResponse(content="پاسخ", model="deepseek-chat", usage=None)
        with patch("services.ai.AIService.chat", return_value=silent):
            chat([AIMessage(role="user", content="سلام")], user_id=USER, platform="telegram")
        row = AIUsage.objects.get(user_id=USER)
        assert row.total_tokens == 0
        assert row.prompt_tokens == 0

    def test_the_command_layer_passes_the_caller_identity(self) -> None:
        with fake_answer():
            chat(
                [AIMessage(role="user", content="ترجمه")],
                user_id=USER,
                platform="telegram",
                feature="translate",
            )
        assert AIUsage.objects.filter(user_id=USER, feature="translate").exists()


class TestLimits:
    """Tier ceilings: plan payload, then paid, then free."""

    def test_a_free_user_gets_the_free_ceiling(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 1000
        settings.AI_TOKENS_PER_MONTH_FREE = 5000
        daily, monthly = usage.limits(user_id=USER, platform="telegram")
        assert (daily, monthly) == (1000, 5000)

    def test_the_plan_quota_wins(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 1000
        settings.AI_TOKENS_PER_DAY_PAID = 9000
        from apps.subscriptions.models import Plan, Subscription

        plan = Plan.objects.create(
            code="pro",
            title="Pro",
            price=100000,
            quotas={"ai_tokens_per_day": 123, "ai_tokens_per_month": 4567},
        )
        Subscription.objects.create(platform="telegram", user_id=USER, plan=plan, is_active=True)
        assert usage.limits(user_id=USER, platform="telegram") == (123, 4567)

    def test_a_subscriber_without_a_quota_falls_back_to_paid(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 1000
        settings.AI_TOKENS_PER_DAY_PAID = 9000
        settings.AI_TOKENS_PER_MONTH_PAID = 90_000
        from apps.subscriptions.models import Plan, Subscription

        plan = Plan.objects.create(code="basic", title="Basic", price=50000)
        Subscription.objects.create(platform="telegram", user_id=USER, plan=plan, is_active=True)
        assert usage.limits(user_id=USER, platform="telegram") == (9000, 90_000)

    def test_tokens_are_summed_per_window(self) -> None:
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 500})
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 300})
        assert usage.tokens_today(user_id=USER, platform="telegram") == 800


class TestEnforcement:
    """A spent window refuses the call; the owner never runs out."""

    def test_a_spent_daily_window_refuses_the_call(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 1000
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 1000})
        with fake_answer() as provider:
            with pytest.raises(AIQuotaExceeded) as err:
                chat(
                    [AIMessage(role="user", content="سلام")],
                    user_id=USER,
                    platform="telegram",
                )
        assert str(err.value) == usage.DAILY_MESSAGE
        assert provider.call_count == 0, "the provider was called past the quota"

    def test_a_spent_monthly_window_refuses_the_call(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 0
        settings.AI_TOKENS_PER_MONTH_FREE = 10
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 10})
        with pytest.raises(AIQuotaExceeded) as err:
            chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform="telegram",
            )
        assert str(err.value) == usage.MONTHLY_MESSAGE

    def test_a_call_under_the_ceiling_goes_through(self, settings) -> None:
        settings.AI_TOKENS_PER_DAY_FREE = 10_000
        with fake_answer() as provider:
            answer = chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform="telegram",
            )
        assert answer.content == "پاسخ"
        assert provider.call_count == 1

    def test_the_owner_is_never_refused(self, settings, monkeypatch) -> None:
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", USER)
        settings.AI_TOKENS_PER_DAY_FREE = 1
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 9999})
        with fake_answer():
            answer = chat(
                [AIMessage(role="user", content="سلام")],
                user_id=USER,
                platform="telegram",
            )
        assert answer.content == "پاسخ"

    def test_the_command_layer_shows_the_refusal_verbatim(self, settings) -> None:
        """The Persian message is shown as-is — no "❌ خطا" wrapper."""
        from apps.ai_services import AICommandError, summarize

        settings.AI_TOKENS_PER_DAY_FREE = 1
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 5})
        with pytest.raises(AICommandError) as err:
            summarize("متن نمونه", user_id=USER, platform="telegram")
        assert str(err.value) == usage.DAILY_MESSAGE

    def test_the_flag_off_records_and_refuses_nothing(self, monkeypatch) -> None:
        monkeypatch.setitem(usage.FEATURE_FLAGS, "AI_QUOTAS", False)
        assert usage.ensure_quota(user_id=USER, platform="telegram") is None
        assert usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 5}) is None
        assert AIUsage.objects.count() == 0


class TestPanelMetrics:
    """The admin Stats section renders the live token figures."""

    def test_admin_stats_aggregates_today_and_month(self) -> None:
        usage.record(
            user_id=USER,
            platform="telegram",
            feature="ask",
            usage={"prompt_tokens": 100, "completion_tokens": 40},
        )
        usage.record(
            user_id="other", platform="telegram", feature="ask", usage={"total_tokens": 60}
        )
        stats = usage.admin_stats()
        assert stats["tokens_today"] == 200
        assert stats["tokens_month"] == 200
        assert stats["calls_today"] == 2
        assert stats["users_today"] == 2
        assert stats["prompt_today"] == 100
        assert stats["completion_today"] == 40
        assert stats["top_users"][0]["tokens"] == 140

    def test_the_stats_screen_shows_the_token_block(self) -> None:
        usage.record(user_id=USER, platform="telegram", usage={"total_tokens": 1234})
        from apps.adminpanel.panel import _stats_screen

        text = _stats_screen().text
        assert "توکن" in text
        assert "1,234" in text
        assert USER in text

    def test_the_flag_off_reports_the_feature_as_disabled(self, monkeypatch) -> None:
        from apps.adminpanel import panel

        monkeypatch.setitem(panel.FEATURE_FLAGS, "AI_QUOTAS", False)
        text = panel._stats_screen().text
        assert "FEATURE_AI_QUOTAS=false" in text

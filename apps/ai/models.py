"""The ``ai_keys`` table: one row per AI provider credential.

Keys are credentials only — they carry **no** conversation state. Chat
history lives in :mod:`apps.chat.models.ChatMessage` keyed by
(platform, user), so rotating or failing over to another key can never
touch what the user said.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class AIKey(models.Model):
    """One provider key with its rotation health.

    The gateway picks the least-recently-used usable row (:func:`apps.ai.
    services.pick_key`), cools a key down after a 429 answer and skips a
    dead credential — but never deactivates it: ``active`` belongs to the
    admin.

    Attributes:
        label: Human name shown in the admin panel.
        provider: ``deepseek`` / ``openai`` / ``gemini``.
        api_key: The raw secret — never sent to any API response.
        api_base: Optional base URL override (``""`` = provider default).
        model_name: Optional model override (``""`` = env/default model).
        active: Admin on/off switch; inactive keys are never picked.
        last_used_at: When the key last completed a call (LRU input).
        rate_limited_until: End of the 429 cooldown window, if any.
        fail_count: Consecutive failures since the last success.
        created_at: Insert time.
        updated_at: Last save time.
    """

    class Provider(models.TextChoices):
        """Supported providers (only base URL / default model differ)."""

        DEEPSEEK = "deepseek", "DeepSeek"
        OPENAI = "openai", "OpenAI"
        GEMINI = "gemini", "Gemini"

    label = models.CharField(max_length=64)
    provider = models.CharField(max_length=16, choices=Provider.choices, default=Provider.DEEPSEEK)
    api_key = models.CharField(max_length=256)
    api_base = models.CharField(max_length=200, blank=True, default="")
    model_name = models.CharField(max_length=64, blank=True, default="")
    active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    rate_limited_until = models.DateTimeField(null=True, blank=True)
    fail_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Table ``ai_keys``, oldest key first (stable LRU tie-break)."""

        db_table = "ai_keys"
        ordering = ("created_at",)

    @property
    def masked(self) -> str:
        """First six + last four characters of the key — never the secret.

        Returns:
            e.g. ``sk-12…ab``; ``•••`` for a too-short value.
        """
        raw = self.api_key or ""
        if len(raw) > 10:
            return f"{raw[:6]}…{raw[-4:]}"
        if len(raw) > 4:
            return f"{raw[:2]}…{raw[-2:]}"
        return "•••" if raw else "—"

    @property
    def is_rate_limited(self) -> bool:
        """Whether the key is still inside its 429 cooldown window."""
        if self.rate_limited_until is None:
            return False
        return self.rate_limited_until > timezone.now()

    def __str__(self) -> str:
        return f"{self.label} [{self.provider}] {self.masked}"


class AIUsage(models.Model):
    """One recorded AI Gateway call: the exact token cost of one request.

    Written by :func:`apps.ai.usage.record` for **every** gateway interaction
    that carries a user (``/ask``, ``/summarize``, ``/translate``, the Mini App
    ask) while ``AI_QUOTAS`` is on. The rows are both the accounting trail the
    admin panel reads and the source of the daily/monthly quota sums.

    Attributes:
        platform: Platform the request came from.
        user_id: Who asked.
        feature: Surface that produced the call (``ask`` / ``summarize`` /
            ``translate`` / ``webapp_ask``).
        model: Provider model that answered.
        prompt_tokens: Exact input tokens reported by the provider.
        completion_tokens: Exact output tokens reported by the provider.
        total_tokens: ``prompt + completion`` (or the provider's own total).
        created_at: When the call completed (indexed for the day/month sums).
    """

    platform = models.CharField(max_length=50, default="telegram", db_index=True)
    user_id = models.CharField(max_length=191, db_index=True)
    feature = models.CharField(max_length=32, default="ask")
    model = models.CharField(max_length=64, blank=True, default="")
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        """Table ``ai_usage``, newest first, one index per quota window."""

        db_table = "ai_usage"
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["platform", "user_id", "-created_at"]),
            models.Index(fields=["created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.platform}:{self.user_id} {self.total_tokens}tok ({self.feature})"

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

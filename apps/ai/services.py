"""The AI gateway: one ``chat()`` in front of every provider key.

Rotation model
--------------
* :func:`pick_key` / :func:`candidate_keys` return **active** keys whose
  cooldown expired, least-recently used first (never-used first, ties by id).
* :func:`chat` walks that list. A 429/quota-style answer cools the key down
  (60 s) and the *next* key is tried transparently; any other error skips the
  key without a cooldown. A success resets ``fail_count`` and stamps
  ``last_used_at``. Nothing ever sets ``active = False`` — the admin owns that.
* With no rows in ``ai_keys`` the gateway falls back to the legacy env key
  (``AI_API_KEY``), so upgrading changes nothing until a key is added.
* With :data:`~config.feature_flags.FEATURE_FLAGS` ``AI_GATEWAY`` off the
  gateway is a pass-through to ``AIService()`` (env config), byte-for-byte the
  pre-gateway behaviour.

Context preservation (important)
--------------------------------
The gateway **never** touches :class:`services.chat.ChatService` or
``ChatMessage``. Conversation history belongs to the caller, is keyed by
(platform, user) and is completely independent of which API key answered;
rotating keys must not append, trim or clear anything there.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.db.models import F, Q
from django.utils import timezone

from config.feature_flags import FEATURE_FLAGS
from services.ai import AIMessage, AIResponse, AIService, AIServiceError

from .models import AIKey

logger = logging.getLogger(__name__)

#: How long a key sits out after a rate-limit answer (seconds).
COOLDOWN_SECONDS = 60

#: Case-insensitive markers that classify an error as rate limiting.
_RATE_MARKERS = ("429", "rate", "quota", "too many")
#: Case-insensitive markers that classify an error as a dead credential.
_AUTH_MARKERS = ("401", "invalid api key", "authentication")

#: Raised when every candidate key has been tried without success.
ALL_KEYS_FAILED = "همه کلیدهای هوش مصنوعی نامعتبر شدند؛ لطفاً کلیدها را بررسی کنید."
#: Raised when keys exist but none is currently usable (all cooling/inactive).
NO_USABLE_KEY = "هیچ کلید فعالی در دسترس نیست؛ کلیدها را بررسی یا فعال کنید."


class AIKeyError(Exception):
    """Raised when an admin key operation is rejected (invalid payload)."""


# --- key selection --------------------------------------------------------


def candidate_keys() -> list[AIKey]:
    """Return usable keys in LRU order: never-used first, ties by id.

    A key is usable when it is ``active`` and either never rate limited or
    its cooldown has expired.

    Returns:
        The ordered candidate list (empty when nothing is usable).
    """
    now = timezone.now()
    usable = Q(rate_limited_until__isnull=True) | Q(rate_limited_until__lt=now)
    return list(
        AIKey.objects.filter(active=True)
        .filter(usable)
        .order_by(F("last_used_at").asc(nulls_first=True), "id")
    )


def pick_key() -> AIKey | None:
    """Return the least-recently-used usable key.

    Returns:
        The best candidate, or ``None`` when every key is inactive/cooling.
    """
    keys = candidate_keys()
    return keys[0] if keys else None


# --- chat -----------------------------------------------------------------


def _classify(exc: AIServiceError) -> str:
    """Classify a provider error.

    Args:
        exc: The error raised by :class:`services.ai.AIService`.

    Returns:
        ``"rate"`` (cooldown applies), ``"auth"`` (dead credential) or
        ``"other"`` (transient — fail over without cooldown).
    """
    text = str(exc).lower()
    if any(marker in text for marker in _RATE_MARKERS):
        return "rate"
    if any(marker in text for marker in _AUTH_MARKERS):
        return "auth"
    return "other"


def _record_failure(key: AIKey, exc: AIServiceError) -> None:
    """Persist one failed attempt: bump ``fail_count`` and maybe cool down.

    Only rate-limit answers start the cooldown; an auth failure merely bumps
    the counter because deactivating a key is an admin decision.

    Args:
        key: The key that just failed.
        exc: The provider error that made it fail.
    """
    key.fail_count = int(key.fail_count or 0) + 1
    if _classify(exc) == "rate":
        key.rate_limited_until = timezone.now() + timedelta(seconds=COOLDOWN_SECONDS)
    key.save()


def _env_chat(messages: list[AIMessage]) -> AIResponse:
    """Run one call against the legacy env-configured credential.

    Args:
        messages: The full message list.

    Returns:
        The provider reply.

    Raises:
        AIServiceError: When ``AI_API_KEY`` is missing or the call fails.
    """
    return AIService().chat(messages)


def chat(
    messages: list[AIMessage],
    *,
    system: str = "",
    model: str = "",
) -> AIResponse:
    """Send one chat completion through the key rotation.

    Never touches the conversation store (see the module docstring): the
    caller owns ``messages`` and the stored history alike.

    Args:
        messages: Full message list, history included.
        system: Optional system prompt, prepended when non-empty.
        model: Optional model override for this single call.

    Returns:
        The provider reply.

    Raises:
        AIServiceError: When every candidate fails (or the legacy env key
            fails while no keys are stored / the flag is off).
    """
    prepared = list(messages)
    if system:
        prepared.insert(0, AIMessage(role="system", content=system))

    # [DISABLED:AI_GATEWAY] legacy single-key path: config comes straight
    # from AI_API_KEY / AI_API_BASE / AI_MODEL. Kept verbatim, never deleted.
    if not FEATURE_FLAGS["AI_GATEWAY"]:
        return _env_chat(prepared)

    keys = candidate_keys()
    if not keys:
        if AIKey.objects.exists():
            # Rows exist but every one is inactive or cooling down.
            raise AIServiceError(NO_USABLE_KEY)
        # No keys stored yet: the env key is the single legacy credential.
        return _env_chat(prepared)

    for key in keys:
        try:
            response = AIService(
                api_key=key.api_key,
                api_base=key.api_base or None,
                model=model or key.model_name or None,
            ).chat(prepared)
        except AIServiceError as exc:
            _record_failure(key, exc)
            logger.warning("AI key #%s failed (%s); failing over", key.pk, exc)
            continue
        key.last_used_at = timezone.now()
        key.fail_count = 0
        key.save()
        return response
    raise AIServiceError(ALL_KEYS_FAILED)


# --- admin CRUD -----------------------------------------------------------


def key_row(key: AIKey) -> dict:
    """Serialize one key for the admin API — masked, never the raw secret.

    Args:
        key: The row to render.

    Returns:
        The API payload for this key.
    """
    return {
        "id": key.pk,
        "label": key.label,
        "provider": key.provider,
        "masked": key.masked,
        "model": key.model_name,
        "active": bool(key.active),
        "rate_limited_until": _iso(key.rate_limited_until),
        "last_used_at": _iso(key.last_used_at),
        "fail_count": int(key.fail_count or 0),
    }


def _iso(value: datetime | None) -> str:
    """Render a timestamp as an ISO string (``""`` when unset).

    Args:
        value: The datetime to render.

    Returns:
        ``value.isoformat()`` or ``""``.
    """
    return value.isoformat() if value else ""


def key_rows() -> list[dict]:
    """Serialize every stored key (oldest first) for the admin API.

    Returns:
        One masked row per key.
    """
    return [key_row(key) for key in AIKey.objects.all().order_by("created_at", "id")]


def create_key(
    *,
    label: str,
    api_key: str,
    provider: str = "",
    api_base: str = "",
    model: str = "",
) -> AIKey:
    """Validate and store a new provider key.

    Args:
        label: Human name for the panel.
        api_key: The raw secret.
        provider: ``deepseek`` / ``openai`` / ``gemini`` (default deepseek).
        api_base: Optional base URL override.
        model: Optional model override.

    Returns:
        The created row.

    Raises:
        AIKeyError: When a required field is empty or the provider unknown.
    """
    clean_label = str(label or "").strip()
    clean_key = str(api_key or "").strip()
    if not clean_label:
        raise AIKeyError("عنوان کلید الزامی است.")
    if not clean_key:
        raise AIKeyError("متن کلید API الزامی است.")
    clean_provider = str(provider or "").strip().lower() or AIKey.Provider.DEEPSEEK
    if clean_provider not in AIKey.Provider.values:
        raise AIKeyError("سرویس‌دهنده نامعتبر است (deepseek، openai یا gemini).")
    return AIKey.objects.create(
        label=clean_label[:64],
        api_key=clean_key[:256],
        provider=clean_provider,
        api_base=str(api_base or "").strip()[:200],
        model_name=str(model or "").strip()[:64],
    )


def mutate_key(key_id: int, action: str) -> AIKey:
    """Toggle ``active`` or delete one key.

    Args:
        key_id: Primary key of the target row.
        action: ``"toggle"`` or ``"delete"``.

    Returns:
        The toggled row (or the deleted row, still in memory).

    Raises:
        AIKeyError: Unknown id or unknown action.
    """
    try:
        key = AIKey.objects.get(pk=key_id)
    except AIKey.DoesNotExist as exc:
        raise AIKeyError("کلید موردنظر پیدا نشد.") from exc
    if action == "toggle":
        key.active = not key.active
        key.save()
        return key
    if action == "delete":
        key.delete()
        return key
    raise AIKeyError("عملیات نامعتبر است.")


__all__ = [
    "AIKeyError",
    "ALL_KEYS_FAILED",
    "NO_USABLE_KEY",
    "candidate_keys",
    "chat",
    "create_key",
    "key_row",
    "key_rows",
    "mutate_key",
    "pick_key",
]

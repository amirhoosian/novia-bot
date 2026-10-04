"""Higher-level AI helpers used by the bot commands.

All three commands (``/ask``, ``/summarize``, ``/translate``) are gated by
``@feature_ready(["AI_API_KEY"], ...)`` in the command layer, so calling them
without a key never reaches this module.
"""

from __future__ import annotations

import logging

from services.ai import AIMessage, AIServiceError

logger = logging.getLogger(__name__)

#: Languages offered by ``/translate``.
LANGUAGES: dict[str, str] = {
    "en": "انگلیسی",
    "fa": "فارسی",
    "ar": "عربی",
    "fr": "فرانسوی",
    "de": "آلمانی",
    "ru": "روسی",
    "tr": "ترکی استانبولی",
    "es": "اسپانیایی",
}

#: Safety net so one huge answer cannot be cut mid-word.
MAX_CHUNK = 3800


class AICommandError(Exception):
    """Raised when an AI command cannot be completed."""


def _chat(
    system: str,
    user: str,
    *,
    user_id: str = "",
    platform: str = "",
    feature: str = "ask",
) -> str:
    """Call the AI with a system + user message and return the text.

    Args:
        system: System prompt.
        user: User content.
        user_id: The human behind the call (enables throttle + quota +
            token accounting).
        platform: Platform the call came from.
        feature: Surface name stored with the usage row.

    Returns:
        The assistant answer.

    Raises:
        AICommandError: If the provider fails, the per-user window is spent
            or the token quota is exhausted (both carry the ready-to-show
            Persian message without any extra prefix).
    """
    try:
        # Multi-key gateway: LRU pick + 429 failover (falls back to the
        # env key while no keys are stored or the flag is off).
        from apps.ai.services import AIQuotaExceeded, AIRateLimited
        from apps.ai.services import chat as gateway_chat

        response = gateway_chat(
            [
                AIMessage(role="system", content=system),
                AIMessage(role="user", content=user),
            ],
            user_id=user_id,
            platform=platform,
            feature=feature,
        )
    except (AIRateLimited, AIQuotaExceeded) as exc:
        logger.info("AI guard refused %s:%s — %s", platform, user_id, exc)
        raise AICommandError(str(exc)) from exc
    except AIServiceError as exc:
        logger.error("AI provider error: %s", exc)
        raise AICommandError(f"ارتباط با سرویس هوش مصنوعی برقرار نشد: {exc}") from exc
    answer_text = (response.content or "").strip()
    if not answer_text:
        raise AICommandError("پاسخی از سرویس هوش مصنوعی دریافت نشد.")
    return answer_text


def summarize(
    text: str,
    style: str = "short",
    *,
    user_id: str = "",
    platform: str = "",
) -> str:
    """Summarise a text.

    Args:
        text: The text to summarise.
        style: ``short``, ``detailed`` or ``bullets``.
        user_id: The human behind the call (enables throttle + quota).
        platform: Platform the call came from.

    Returns:
        The summary.

    Raises:
        AICommandError: If the text is empty, the provider fails or the
            user's throttle/quota refuses the call.
    """
    if not text.strip():
        raise AICommandError("متنی برای خلاصه‌سازی نفرستاده‌اید.")
    instructions = {
        "short": "در حداکثر ۳ جمله خلاصه کن.",
        "detailed": "به‌صورت کامل و بخش‌بخش خلاصه کن.",
        "bullets": "به‌صورت فهرست نکات کلیدی خلاصه کن.",
    }
    system = (
        "You are a study assistant for Persian students. "
        "Summarise the user's text faithfully. "
        "Reply in the same language as the text. " + instructions.get(style, instructions["short"])
    )
    return _chat(system, text, user_id=user_id, platform=platform, feature="summarize")


def translate(
    text: str,
    target: str,
    *,
    user_id: str = "",
    platform: str = "",
) -> str:
    """Translate a text into ``target``.

    Args:
        text: The text to translate.
        target: Two-letter code, see :data:`LANGUAGES`.
        user_id: The human behind the call (enables throttle + quota).
        platform: Platform the call came from.

    Returns:
        The translation.

    Raises:
        AICommandError: If the text is empty, the language is unknown or the
            user's throttle/quota refuses the call.
    """
    if not text.strip():
        raise AICommandError("متنی برای ترجمه نفرستاده‌اید.")
    code = (target or "").strip().lower()[:2]
    if code not in LANGUAGES:
        raise AICommandError(
            "زبان مورد نظر پشتیبانی نمی‌شود. زبان‌های موجود: "
            + ", ".join(f"{k} ({v})" for k, v in LANGUAGES.items())
        )
    name = LANGUAGES[code]
    system = (
        f"You are a professional translator. Translate the user's text into {name} "
        "({code}). Keep the meaning, tone and formatting. Reply with the translation only."
    )
    return _chat(system, text, user_id=user_id, platform=platform, feature="translate")


def answer(
    question: str,
    history: list | None = None,
    *,
    user_id: str = "",
    platform: str = "",
    feature: str = "ask",
) -> str:
    """Answer a question, optionally using the chat history.

    Args:
        question: The user's question.
        history: ``ChatMessage``-like objects (``role``/``content``).
        user_id: The human behind the call (enables throttle + quota +
            token accounting).
        platform: Platform the call came from.
        feature: Surface name stored with the usage row.

    Returns:
        The answer.

    Raises:
        AICommandError: If the provider fails or the user's throttle/quota
            refuses the call (both carry a ready-to-show Persian message).
    """
    system = (
        "You are a helpful AI assistant for students. "
        "Answer in Persian when the user writes in Persian, otherwise answer in English. "
        "Be concise and educational."
    )
    messages: list[AIMessage] = [AIMessage(role="system", content=system)]
    for message in history or []:
        messages.append(
            AIMessage(role=message.role, content=message.content)  # type: ignore[arg-type]
        )
    messages.append(AIMessage(role="user", content=question))
    try:
        from apps.ai.services import AIQuotaExceeded, AIRateLimited
        from apps.ai.services import chat as gateway_chat

        return gateway_chat(
            messages, user_id=user_id, platform=platform, feature=feature
        ).content.strip()
    except (AIRateLimited, AIQuotaExceeded) as exc:
        logger.info("AI guard refused %s:%s — %s", platform, user_id, exc)
        raise AICommandError(str(exc)) from exc
    except AIServiceError as exc:
        logger.error("AI provider error: %s", exc)
        raise AICommandError(f"ارتباط با سرویس هوش مصنوعی برقرار نشد: {exc}") from exc


def ai_error_text(exc: Exception) -> str:
    """Render an AI failure for the chat without double-prefixing it.

    The throttle (``RATE_LIMITING``) and quota (``AI_QUOTAS``) refusals arrive
    as ready-to-show Persian messages that already lead with an emoji (``⚠️``
    / ``⛔️``); every other failure keeps the usual ``❌`` prefix.

    Args:
        exc: The caught AI error.

    Returns:
        The message to send verbatim.
    """
    text = str(exc)
    return text if text[:1] in {"⚠", "⛔", "❌"} else f"❌ {text}"


def split_for_send(text: str, size: int = MAX_CHUNK) -> list[str]:
    """Split a long answer into Bale-sized chunks.

    Args:
        text: The full answer.
        size: Maximum characters per chunk.

    Returns:
        A list of chunks (never empty for a non-empty input).
    """
    if not text:
        return []
    return [text[i : i + size] for i in range(0, len(text), size)]

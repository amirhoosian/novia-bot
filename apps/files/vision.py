"""AI vision fallback for images that OCR cannot read.

Tesseract does well on printed pages but poorly on handwriting, diagrams and
low-quality photos. When the OCR result looks weak, we can ask a vision-capable
model to transcribe the image instead.

This is **entirely optional and graceful**:

* without ``AI_API_KEY`` nothing happens and the plain OCR text is used;
* without a vision-capable model configured, nothing happens;
* any failure falls back silently to the OCR result.

Set ``AI_VISION_MODEL`` to enable it (e.g. a model that accepts images).
"""

from __future__ import annotations

import base64
import logging
import os
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Below this score the OCR text is considered poor and vision is attempted.
POOR_OCR_SCORE = 2.0

#: Languages Tesseract reads well enough that vision is not worth calling.
STRONG_LANGUAGES = ("eng",)

_PROMPT = (
    "این تصویر را دقیق رونویسی کن. متن را همان‌طور که هست بنویس، "
    "با حفظ ساختار، فاصله‌ها و علائم. اگر متنی وجود ندارد، فقط بنویس: «متنی یافت نشد»."
)


@dataclass(frozen=True)
class VisionResult:
    """Outcome of a vision transcription attempt.

    Attributes:
        text: The transcribed text (empty when unavailable).
        used: Whether the vision model produced the text.
        reason: Why vision was skipped or failed (for logging/UI).
    """

    text: str = ""
    used: bool = False
    reason: str = ""


def is_configured() -> bool:
    """Return whether a vision fallback is available.

    Returns:
        ``True`` only when both ``AI_API_KEY`` and ``AI_VISION_MODEL`` are set.
    """
    return bool(os.getenv("AI_API_KEY", "").strip() and os.getenv("AI_VISION_MODEL", "").strip())


def should_try(text: str, score: float, language: str = "fas+eng") -> bool:
    """Decide whether the vision fallback is worth calling.

    Args:
        text: Text produced by OCR.
        score: Quality score of the OCR result.
        language: Tesseract language string used.

    Returns:
        ``True`` when vision should be attempted.
    """
    if not is_configured():
        return False
    if len((text or "").strip()) >= 40 and score >= POOR_OCR_SCORE:
        return False
    # Pure-Latin OCR is usually reliable; Persian/handwriting is not.
    if language in STRONG_LANGUAGES and score >= POOR_OCR_SCORE:
        return False
    return True


def transcribe_image(data: bytes, filename: str = "image.jpg") -> VisionResult:
    """Ask a vision model to transcribe an image.

    Args:
        data: Raw image bytes.
        filename: Original name, used for the MIME type guess.

    Returns:
        A :class:`VisionResult`; ``used`` is ``False`` on any problem.
    """
    if not is_configured():
        return VisionResult(reason="پیکربندی نشده")

    mime = "image/jpeg"
    lowered = (filename or "").lower()
    if lowered.endswith(".png"):
        mime = "image/png"
    elif lowered.endswith((".webp", ".heic", ".heif")):
        mime = "image/webp" if lowered.endswith(".webp") else "image/heic"

    # The gateway import is attempted first; a legacy install falls back to the
    # single-key service inside the guarded block below.

    encoded = base64.b64encode(data).decode()
    payload = f"data:{mime};base64,{encoded}"

    try:
        # Route through the core gateway (apps.ai) rather than the legacy
        # single-key service: the vision call then shares the same key
        # rotation, rate limiting and token accounting as every other AI call.
        try:
            from apps.ai.services import AIMessage as GatewayMessage
            from apps.ai.services import chat as gateway_chat

            response = gateway_chat(
                [
                    GatewayMessage(
                        role="user",
                        content=[
                            {"type": "text", "text": _PROMPT},
                            {"type": "image_url", "image_url": {"url": payload}},
                        ],
                    )
                ],
                model=os.getenv("AI_VISION_MODEL", "").strip(),
                feature="vision",
            )
        except ImportError:
            # The gateway module is optional (some installs run legacy only).
            from services.ai import AIMessage, AIService

            response = AIService(model=os.getenv("AI_VISION_MODEL", "").strip()).chat(
                [
                    AIMessage(
                        role="user",
                        content=[
                            {"type": "text", "text": _PROMPT},
                            {"type": "image_url", "image_url": {"url": payload}},
                        ],
                    )
                ]
            )
    except Exception as exc:  # includes AIServiceError
        logger.info("Vision fallback unavailable: %s", exc)
        return VisionResult(reason="مدل بینایی در دسترس نیست")

    text = (getattr(response, "content", "") or "").strip()
    if not text:
        return VisionResult(reason="پاسخی دریافت نشد")
    return VisionResult(text=text, used=True)

"""The Persian ``/status`` report.

Kept separate from the command layer so the same text can be reused by the
admin panel and by tests.
"""

from __future__ import annotations

import os

#: Persian display names for the platforms the user can talk to.
#: Anything else falls back to the raw code.
PLATFORM_LABELS = {"telegram": "تلگرام"}


def platform_label(platform: str) -> str:
    """Return the Persian display name of a platform.

    Args:
        platform: Platform code, e.g. ``telegram``.

    Returns:
        A Persian label, or the code itself when unknown.
    """
    return PLATFORM_LABELS.get((platform or "").strip().lower(), (platform or "").strip())


def _on(flag: str) -> bool:
    """Return whether a feature flag is on.

    Args:
        flag: Flag name.

    Returns:
        The resolved boolean.
    """
    from config.feature_flags import is_enabled

    return is_enabled(flag)


def _ai_state() -> tuple[str, str]:
    """Return the (icon, label) for the AI feature.

    Returns:
        A ``(icon, label)`` pair.
    """
    if not os.getenv("AI_API_KEY", "").strip():
        return "🚧", "به‌زودی (کلید تنظیم نشده)"
    return "✅", "فعال"


def build_status_report() -> str:
    """Build the ``/status`` report.

    Returns:
        The Persian multi-line report.
    """
    from apps.core.decorators import missing_env_vars
    from apps.core.permissions import platform_enabled
    from apps.payments.card import payment_mode

    ai_icon, ai_label = _ai_state()
    card_icon = "✅" if payment_mode() == "card" else "🚧"
    card_label = "فعال (کارت به کارت)" if payment_mode() == "card" else "غیرفعال"

    # The disabled platform is not named: /status is user-facing copy and the
    # only platform users need to know about is the one they are talking to.
    from apps.core.permissions import default_platform

    active = default_platform()
    lines = [
        "📊 وضعیت ربات",
        "━━━━━━━━━━━━━━━━━",
        f"{'✅' if platform_enabled(active) else '⛔️'} " f"پلتفرم فعال: {platform_label(active)}",
    ]
    lines += [
        f"{'✅' if _on('FILES') else '⛔️'} ابزارهای فایل: "
        f"{'فعال' if _on('FILES') else 'غیرفعال'}",
        f"{card_icon} پرداخت کارت به کارت: {card_label}",
        "🚧 درگاه خودکار: به‌زودی",
        "🚧 رمزارز: به‌زودی",
        f"{ai_icon} AI: {ai_label}",
        "🚧 اپلیکیشن کوچک (Mini App): "
        f"{'فعال' if os.getenv('MINIAPP_URL', '').strip() else 'به‌زودی'}",
    ]
    if missing_env_vars(["TELEGRAM_BOT_TOKEN"]):
        lines.append("⚠️ توکن ربات تلگرام تنظیم نشده است.")
    return "\n".join(lines)

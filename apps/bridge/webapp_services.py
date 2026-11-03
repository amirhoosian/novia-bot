"""Business logic behind the WebApp pages.

The views in :mod:`apps.bridge.webapp_views` are deliberately dumb: they check
the Telegram signature, call one function here, and serialise the result. Every
decision — which transactions count, how the system load is summarised, which
tools a category shows — is made here so it can be unit-tested without HTTP.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.core.roles import RoleFacts, RoleService
from apps.files.services import human_size
from apps.files.tools import ACTION_HELP
from apps.users.models import UserProfile, UserRole

#: How many rows each history list returns.
HISTORY_LIMIT = 12

#: Tools grouped into the four chips of the Tools page, with the emoji each
#: card shows. Order is the order the grid renders in.
TOOL_CATEGORIES: dict[str, dict[str, str]] = {
    "docs": {
        "extract": "📄",
        "convert": "🔁",
        "merge": "🧩",
        "split": "✂️",
        "compress": "🗜️",
        "pdf_watermark": "💧",
        "pdf_rotate": "🔄",
        "pdf_lock": "🔒",
        "pdf_unlock": "🔓",
        "pdf_delete_pages": "🗑️",
        "pdf_extract_pages": "📌",
        "archive_lock": "🔒",
        "archive_unlock": "🔓",
    },
    "images": {
        "ocr": "👁️",
        "img2pdf": "🖼️",
        "pdf2img": "🎞️",
        "resize": "📐",
        "compress_img": "🗜️",
        "img_watermark": "💧",
        "steg_hide": "🕵️",
        "steg_reveal": "👁",
    },
    "text": {
        "wordcount": "🔢",
        "fix_persian": "🔤",
        "sort_lines": "↕️",
        "add_numbers": "🔢",
        "reverse_text": "🔃",
        "upper": "🔠",
        "lower": "🔡",
        "trim": "✂️",
        "count": "🔍",
        "dedupe": "♻️",
    },
}

#: Emoji per category, for the filter chips.
CATEGORY_ICONS = {"all": "✨", "docs": "📄", "images": "🖼️", "text": "📝"}


#: Tools that work on plain text: the UI offers a textarea, and the API accepts
#: either pasted text or a text file for them.
TEXT_ONLY_ACTIONS: frozenset[str] = frozenset(
    {
        "wordcount",
        "fix_persian",
        "sort_lines",
        "add_numbers",
        "reverse_text",
        "upper",
        "lower",
        "trim",
        "count",
        "dedupe",
    }
)


def is_text_only(action: str) -> bool:
    """Whether a tool works on text rather than on a file.

    Args:
        action: Tool id.

    Returns:
        ``True`` for the text tools, ``False`` for everything else.
    """
    return action in TEXT_ONLY_ACTIONS


@dataclass
class ToolCard:
    """One tile in the Tools grid."""

    action: str
    label: str
    icon: str
    category: str

    def as_dict(self) -> dict[str, str]:
        """Return the JSON shape the grid consumes."""
        return asdict(self)


def tool_catalog() -> list[dict[str, str]]:
    """Return every tool the WebApp may run, with its label and icon.

    Returns:
        A list of :class:`ToolCard` payloads, ordered by category then name.
    """
    cards: list[ToolCard] = []
    for category, actions in TOOL_CATEGORIES.items():
        for action, icon in actions.items():
            cards.append(
                ToolCard(
                    action=action,
                    label=ACTION_HELP.get(action, action),
                    icon=icon,
                    category="text" if is_text_only(action) else category,
                )
            )
    return [card.as_dict() for card in cards]


def _profile(user_id: str, platform: str) -> UserProfile | None:
    """Return the profile row, if the user has ever written to the bot."""
    return UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()


def dashboard(*, user_id: str, platform: str) -> dict[str, Any]:
    """Build the Home page payload.

    Args:
        user_id: Verified platform user id.
        platform: Platform name.

    Returns:
        Profile, role facts and the counters the home cards display.
    """
    from apps.chat.models import ChatMessage
    from apps.files.models import ProcessedFile
    from apps.wallet.services import WalletService

    facts = RoleService.facts(user_id=user_id, platform=platform)
    profile = _profile(user_id, platform)

    return {
        "user": {
            "user_id": str(user_id),
            "name": profile.display_name if profile else "کاربر نویدیا",
            "username": profile.username if profile else "",
            "avatar_initial": (profile.display_name.strip()[:1] if profile else "ن"),
            "member_since": (
                profile.first_seen_at.isoformat() if profile and profile.first_seen_at else ""
            ),
            "is_banned": bool(profile and profile.is_banned),
        },
        "role": facts.as_dict(),
        "balance": WalletService.balance_of(user_id=user_id, platform=platform),
        "stats": {
            "messages": ChatMessage.objects.filter(
                platform=platform, platform_user_id=str(user_id)
            ).count(),
            "conversions": ProcessedFile.objects.filter(
                user_id=str(user_id), platform=platform
            ).count(),
            "files": ProcessedFile.objects.filter(user_id=str(user_id), platform=platform).count(),
        },
        "recent": _recent_conversions(user_id=user_id, platform=platform),
    }


def _recent_conversions(*, user_id: str, platform: str, limit: int = 5) -> list[dict]:
    """Return the user's most recent conversions, newest first."""
    from apps.files.models import ProcessedFile

    rows = ProcessedFile.objects.filter(user_id=str(user_id), platform=platform).order_by(
        "-created_at"
    )[:limit]
    return [
        {
            "action": row.command,
            "summary": (row.result_summary or "")[:160],
            "filename": row.result_filename or "",
            "at": row.created_at.isoformat(),
        }
        for row in rows
    ]


def wallet(*, user_id: str, platform: str) -> dict[str, Any]:
    """Build the Wallet page payload: balance, plans and transaction history."""
    from apps.subscriptions.services import SubscriptionService
    from apps.wallet.services import WalletService

    facts = RoleService.facts(user_id=user_id, platform=platform)
    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    plans = SubscriptionService.active_plans()

    return {
        "balance": WalletService.balance_of(user_id=user_id, platform=platform),
        "role": facts.as_dict(),
        "subscription": {
            "plan": subscription.plan.title if subscription and subscription.plan else "",
            "active": bool(subscription and subscription.is_valid),
            "expires_at": (
                subscription.expires_at.isoformat()
                if subscription and subscription.expires_at
                else ""
            ),
            "remaining_days": subscription.remaining_days if subscription else 0,
        },
        "plans": [
            {
                "code": plan.code,
                "title": plan.title,
                "description": plan.description,
                "price": plan.price,
                "duration_days": plan.duration_days,
                "is_default": plan.is_default,
            }
            for plan in plans
        ],
        "transactions": _transactions(user_id=user_id, platform=platform),
    }


def _transactions(*, user_id: str, platform: str, limit: int = HISTORY_LIMIT) -> list[dict]:
    """Return wallet movements, newest first, with Persian-facing labels."""
    from apps.wallet.services import WalletService

    history = WalletService.history(user_id=user_id, platform=platform, limit=limit)
    labels = {
        "deposit": "واریز",
        "withdraw": "برداشت",
        "payment": "پرداخت",
        "refund": "بازگشت وجه",
        "adjust": "اصلاح دستی",
    }
    return [
        {
            "type": row.type,
            "label": labels.get(row.type, row.type),
            "amount": row.amount,
            "balance_after": row.balance_after,
            "description": row.description or "",
            "at": row.created_at.isoformat(),
        }
        for row in history
    ]


def _system_load() -> dict[str, Any]:
    """Summarise the host's load, degrading gracefully everywhere."""
    try:
        one, five, fifteen = os.getloadavg()
    except (OSError, AttributeError):  # pragma: no cover - platform without getloadavg
        return {"available": False, "percent": 0.0, "text": "نامشخص"}
    percent = round(one / (os.cpu_count() or 1) * 100, 1)
    return {"available": True, "percent": percent, "text": f"{one:.2f}"}


def admin_overview(*, user_id: str, platform: str) -> dict[str, Any]:
    """Build the Admin dashboard payload.

    Args:
        user_id: Caller id, must be admin or owner.
        platform: Platform name.

    Returns:
        KPI cards plus a searchable list of users with their roles.

    Raises:
        PermissionError: When the caller is neither admin nor owner.
    """
    if not RoleService.is_staff(user_id=user_id, platform=platform):
        raise PermissionError("دسترسی مدیریتی لازم است.")

    from apps.adminpanel.services import AdminService
    from apps.files.models import ProcessedFile
    from apps.payments.models import PaymentRequest, PaymentRequestStatus

    today = timezone.localdate()
    revenue = sum(
        request.amount
        for request in PaymentRequest.objects.filter(status=PaymentRequestStatus.APPROVED)
    )

    profiles = list(UserProfile.objects.all().order_by("-last_seen_at")[:50])
    admins = {(row.user_id, row.platform) for row in AdminService.list_admins(platform)}

    users = []
    for profile in profiles:
        role = RoleService.resolve(user_id=profile.user_id, platform=profile.platform)
        users.append(
            {
                "user_id": profile.user_id,
                "name": profile.display_name,
                "username": profile.username,
                "role": role,
                "badge": RoleService.facts(
                    user_id=profile.user_id, platform=profile.platform
                ).badge,
                "last_seen": profile.last_seen_at.isoformat(),
                "is_admin_record": (profile.user_id, profile.platform) in admins,
            }
        )

    return {
        "kpis": {
            "total_users": UserProfile.objects.count(),
            "active_users": UserProfile.objects.filter(
                last_seen_at__gte=timezone.now() - timedelta(days=7)
            ).count(),
            "conversions_today": ProcessedFile.objects.filter(created_at__date=today).count(),
            "revenue": revenue,
            "load": _system_load(),
        },
        "roles": [
            {"value": UserRole.OWNER, "label": "مدیر اصلی"},
            {"value": UserRole.ADMIN, "label": "ادمین"},
            {"value": UserRole.PREMIUM, "label": "کاربر ویژه"},
            {"value": UserRole.FREE, "label": "کاربر عادی"},
        ],
        "users": users,
        "file_limit_mb": facts_limit_mb(),
    }


def facts_limit_mb() -> int:
    """Return the configured basic file limit in megabytes."""
    from apps.core.system_config import service_limits

    return int(service_limits().get("max_file_bytes_free", 0) or 0) // (1024 * 1024)


def state(*, user_id: str, platform: str) -> dict[str, Any]:
    """Everything the SPA needs on first paint, in one round trip.

    The Mini App opens inside Telegram where every request costs the user a
    spinner; bootstrapping with a single call keeps first paint instant.
    """
    return {
        "dashboard": dashboard(user_id=user_id, platform=platform),
        "wallet": wallet(user_id=user_id, platform=platform),
        "tools": tool_catalog(),
    }


def describe_size(size: int) -> str:
    """Format a byte count for the file preview card."""
    return human_size(size)


@dataclass
class ConvertRequest:
    """A parsed ``/convert`` call from the browser.

    Attributes:
        action: Tool id, e.g. ``compress``.
        filename: Original file name.
        data: Raw bytes.
        text: Text payload for the text-only tools.
        argument: Optional argument (``pdf``, ``1-3``, a password, …).
    """

    action: str
    filename: str = ""
    data: bytes = b""
    text: str = ""
    argument: str = ""
    facts: RoleFacts | None = field(default=None)


__all__ = [
    "CATEGORY_ICONS",
    "ConvertRequest",
    "TEXT_ONLY_ACTIONS",
    "TOOL_CATEGORIES",
    "admin_overview",
    "describe_size",
    "facts_limit_mb",
    "is_text_only",
    "state",
    "tool_catalog",
    "wallet",
]

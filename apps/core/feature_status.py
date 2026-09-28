"""Feature readiness reporting (used by the ``/status`` command).

A feature is in one of three states:

* ``active``    — every required env var is set and its feature flag is on.
* ``under_dev`` — the feature flag is on but a required key is missing.
* ``disabled``  — the feature flag is off (or the whole module is off).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from config.feature_flags import FEATURE_FLAGS

from .decorators import missing_env_vars


class FeatureStatus:
    """String constants for the three possible feature states."""

    ACTIVE = "active"
    UNDER_DEV = "under_dev"
    DISABLED = "disabled"


#: Persian labels for each state.
STATUS_LABELS: dict[str, str] = {
    FeatureStatus.ACTIVE: "✅ فعال",
    FeatureStatus.UNDER_DEV: "🚧 در حال توسعه",
    FeatureStatus.DISABLED: "⛔️ غیرفعال",
}


@dataclass(frozen=True)
class Feature:
    """Static description of one bot feature.

    Attributes:
        key: Machine name (e.g. ``ai``).
        title: Persian title shown in ``/status``.
        flag: Feature flag name in ``config.feature_flags`` (``None`` = always on).
        required_env_vars: Env vars that must be present for the feature to be active.
        commands: Bot commands served by this feature.
    """

    key: str
    title: str
    flag: str | None
    required_env_vars: tuple[str, ...] = ()
    commands: tuple[str, ...] = field(default_factory=tuple)


#: Every feature exposed through ``/status``.
FEATURES: tuple[Feature, ...] = (
    Feature("ai", "هوش مصنوعی", "AI_ASK", ("AI_API_KEY",), ("/ask", "/summarize", "/translate")),
    Feature(
        "payments",
        "پرداخت و اشتراک",
        "SUBSCRIPTION",
        ("BALE_PROVIDER_TOKEN",),
        ("/subscribe", "/plans"),
    ),
    Feature("wallet", "کیف پول", "WALLET", (), ("/wallet", "/history", "/deposit")),
    Feature(
        "files", "ابزار فایل (آفلاین)", "FILES", (), ("/extract", "/wordcount", "/convert", "/ocr")
    ),
    Feature("admin", "پنل مدیریت", "ADMIN_PANEL", (), ("/admin", "/admin_broadcast")),
)


def get_status(feature: Feature) -> str:
    """Resolve the current state of a feature.

    Args:
        feature: The feature to inspect.

    Returns:
        One of :class:`FeatureStatus` values.
    """
    if feature.flag and not FEATURE_FLAGS.get(feature.flag, True):
        return FeatureStatus.DISABLED
    if missing_env_vars(feature.required_env_vars):
        return FeatureStatus.UNDER_DEV
    return FeatureStatus.ACTIVE


def status_lines() -> list[str]:
    """Build the Persian body of the ``/status`` report.

    Returns:
        A list of ready-to-send lines, one per feature.
    """
    lines = ["🩺 وضعیت سرویس‌ها:", ""]
    for feature in FEATURES:
        state = get_status(feature)
        env_hint = (
            f" (نیاز: {', '.join(feature.required_env_vars)})" if feature.required_env_vars else ""
        )
        lines.append(f"{STATUS_LABELS[state]} — {feature.title}{env_hint}")
    missing = missing_env_vars([v for f in FEATURES for v in f.required_env_vars])
    if missing:
        lines += ["", f"🔑 کلیدهای تنظیم‌نشده: {', '.join(sorted(set(missing)))}"]
    else:
        lines += ["", "🔑 همه کلیدهای لازم تنظیم شده‌اند."]
    return lines


def boot_keys() -> dict[str, bool]:
    """Report whether each key required to boot the bot is present.

    Returns:
        Mapping of env var name to ``True`` when set.
    """
    keys = ["BALE_BOT_TOKEN", "DJANGO_SECRET_KEY", "BALE_WEBHOOK_SECRET"]
    return {k: bool(os.environ.get(k)) for k in keys}

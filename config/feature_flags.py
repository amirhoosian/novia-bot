"""Central feature flags for nodia-bot.

Every feature in this project must be behind a flag (see ``.agentrules`` §5).
Flags default to the v1 posture of the bot: **Bale + AI chat only**.

Re-enable any feature without touching code by setting the matching environment
variable in ``.env``::

    FEATURE_FILE_TRANSFER=true
    FEATURE_JWT_API=true
    FEATURE_MULTI_PLATFORM_LINK=true
    FEATURE_ASYNC_TASKS=true
    FEATURE_TELEGRAM_RUBIKA=true
    FEATURE_FILE_LOG=true
    FEATURE_CUSTOM_USER=true
    FEATURE_WEBAPP=true
    FEATURE_BILLING=true
    FEATURE_ANALYTICS=true
    FEATURE_LOGS=true
    FEATURE_ERROR_MONITOR=true
    FEATURE_FILE_PV_DELIVERY=true
    FEATURE_AI_GATEWAY=true
    FEATURE_ADMIN_INLINE=true
    FEATURE_MENU_V2=true
    FEATURE_USER_DASHBOARDS=true
    FEATURE_PANEL_LIFECYCLE=true
    FEATURE_RATE_LIMITING=true
    FEATURE_AI_QUOTAS=true
    FEATURE_WEBHOOK_STRICT=true
    FEATURE_FILE_TOOLS_SUITE=true
    FEATURE_SERVICE_TOGGLES=true
    FEATURE_FREE_TIER=true

Disabled blocks in the codebase are tagged with ``# [DISABLED:FEATURE_NAME]``
(see ``docs/DISABLED_FEATURES.md``). Never delete a disabled block.
"""

from __future__ import annotations

import os

# Master switch: True forces every flag on (useful while migrating).
FORCE_ALL_ENABLED = os.getenv("FEATURE_FORCE_ALL", "false").strip().lower() == "true"

#: Default state of every flag for v1 (Bale-only student AI bot).
DEFAULT_FLAGS: dict[str, bool] = {
    # [DISABLED:FILE_TRANSFER] cross-platform file relay (services/tasks/commands/API)
    "FILE_TRANSFER": False,
    # [DISABLED:JWT_API] DRF JWT auth + account endpoints (not needed for webhooks)
    "JWT_API": False,
    # [DISABLED:MULTI_PLATFORM_LINK] identity linking across platforms
    "MULTI_PLATFORM_LINK": False,
    # [DISABLED:ASYNC_TASKS] Celery/Redis — tasks run synchronously (eager)
    "ASYNC_TASKS": False,
    # [DISABLED:TELEGRAM_RUBIKA] Telegram + Rubika connectors/webhooks
    "TELEGRAM_RUBIKA": False,
    # Telegram is the primary platform; enabled independently of Rubika.
    "TELEGRAM": True,
    # [DISABLED:FILE_LOG] file-transfer logging model/API surface
    "FILE_LOG": False,
    # [DISABLED:CUSTOM_USER] complex custom user model & account flows (kept for schema)
    "CUSTOM_USER": False,
    # --- active in v1 ---
    "BALE_CONNECTOR": True,  # Bale messenger is the only supported platform
    "AI_ASK": True,  # /ask command (DeepSeek V3.2 / GLM-4.5)
    "SUBSCRIPTION": True,  # plans, discounts, exemptions, subscriptions
    "WALLET": True,  # user wallet + transaction history
    "PAYMENTS": True,  # Bale Wallet invoices (Bale wallet is the only method)
    "ADMIN_PANEL": True,  # in-bot admin panel with approvals
    "FILES": True,  # offline file features (no AI required)
    "SUPPORT": True,  # support tickets (user <-> admin) + ticket list
    "FILE_CLEANUP": True,  # auto-delete temporary uploads after 3 hours
    "REALTIME_PROGRESS": True,  # live download % / animated processing / upload %
    "WEBAPP": True,  # Telegram Mini App pages + JSON API (tools, wallet, admin)
    # Off until FORCE_JOIN_CHANNELS names at least one channel: gates the whole
    # bot behind a "join our channel" screen verified with getChatMember.
    "FORCE_JOIN": False,  # mandatory channel membership
    # The offline direct-link downloader (/download <url>): a plain HTTP(S) GET
    # with size checks, no credentials and no private-address access.
    "URL_UPLOADER": True,  # download a public HTTP(S) file and deliver it here
    # Commercial engine: plan CRUD + quotas/features, coupon engine, manual
    # balance/subscription overrides and the dynamic gateway config API.
    "BILLING": True,  # /api/v1/admin/{plans,coupons,users,config,cards}/
    # Revenue/consumption metrics + CSV export behind /api/v1/admin/analytics/.
    "ANALYTICS": True,  # dashboards, tool consumption, CSV export
    # Operational event log + the Telegram log channel (dynamic config,
    # forwarded-channel setup, inline top-up approvals posted to the channel).
    "LOGS": True,  # apps/logs: event records + channel dispatch + #/admin config
    # Uncaught-exception interceptor: SystemErrorLog rows + /health_errors.
    "ERROR_MONITOR": True,  # apps/core/errors.py middleware, signal, owner report
    # WebApp file tools push the processed file into the user's Telegram
    # private message (sendDocument) instead of handing the browser a link.
    "FILE_PV_DELIVERY": True,  # webapp convert -> Telegram PV delivery
    # Multi-key AI gateway: DB-stored provider keys with LRU pick, 429
    # cooldown and seamless failover (apps/ai). Off = legacy single env key.
    "AI_GATEWAY": True,  # apps/ai: /api/v1/admin/ai/keys/ + rotated chat calls
    # Native inline glass-button super-admin panel for /admin.
    "ADMIN_INLINE": True,  # inline glass-button super-admin panel for /admin
    # Role-based persistent reply keyboards: the five-button user menu plus
    # the owner-only "⚙️ پنل مدیریت ارشد" trigger row.
    "MENU_V2": True,  # role-based reply keyboards (regular user / admins)
    # User dashboard screens behind the same reply keys: subscription status +
    # plan tiers with inline checkout, wallet balance + quick top-up, support.
    "USER_DASHBOARDS": True,  # user: inline dashboards (plans/wallet/support)
    # Zero-clutter chat lifecycle: DB-backed last_active_inline_msg_id (FSM),
    # the universal "❌ بستن" action and parent-menu cleanup on workflow start.
    "PANEL_LIFECYCLE": True,  # single active panel + close button + cleanup
    # Sliding-window per-user throttling in front of the webhook, the AI
    # gateway and the file tools (apps/core/ratelimit.py).
    "RATE_LIMITING": True,  # per-user sliding-window rate limiter
    # Exact input/output token accounting per user plus daily/monthly token
    # quotas driven by the subscription tier (apps/ai/usage.py).
    "AI_QUOTAS": True,  # AI token accounting + tier quotas + admin metrics
    # Webhook error semantics: 400 for client errors, 503 for transient
    # DB/service timeouts (so the platform retries), 200 for internal bugs.
    "WEBHOOK_STRICT": True,  # strict 400/503 webhook error handling
    # Universal file suite: full format converter (docx/xlsx/pptx/images/
    # audio), PDF lock/unlock, corrupt & repair tools, async execution.
    "FILE_TOOLS_SUITE": True,  # converter + corrupt/repair + async execution
    # Strict visibility policy: a switched-off service is HIDDEN from the
    # rendered keyboards entirely (no dead button, no "access denied" popup),
    # driven by the runtime AI_ENABLED / FILE_TOOLS_ENABLED / PAYMENTS_ENABLED
    # switches in apps/core/bot_settings.py.
    "SERVICE_TOGGLES": True,  # hide disabled services instead of showing them
    # Free-tier deployment: every AI entry point (chat, summary, translate,
    # vision/OCR) is removed from every rendered menu — no AI button anywhere,
    # owner included. The /ask-style commands themselves stay reachable.
    "FREE_TIER": False,  # strip every AI button out of all menus
}


def _read_flag(name: str, default: bool) -> bool:
    """Read a single flag from the environment.

    Args:
        name: Flag key, e.g. ``FILE_TRANSFER``.
        default: Value used when the environment variable is not set.

    Returns:
        The resolved boolean value of the flag.
    """
    if FORCE_ALL_ENABLED:
        return True
    raw = os.getenv(f"FEATURE_{name}")
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def build_flags() -> dict[str, bool]:
    """Resolve every feature flag (defaults overridden by ``FEATURE_*`` env vars).

    Returns:
        Mapping of flag name to boolean state.
    """
    return {name: _read_flag(name, default) for name, default in DEFAULT_FLAGS.items()}


#: Resolved flags — import this, do not call :func:`build_flags` repeatedly.
FEATURE_FLAGS: dict[str, bool] = build_flags()


def is_enabled(name: str) -> bool:
    """Return whether the named feature flag is enabled.

    Args:
        name: Flag key, e.g. ``FILE_TRANSFER``.

    Returns:
        ``True`` when enabled; unknown names return ``False``.

    Raises:
        KeyError: If ``name`` is not a registered flag.
    """
    if name not in DEFAULT_FLAGS:
        raise KeyError(f"Unknown feature flag: {name}")
    return FEATURE_FLAGS[name]

"""Live system configuration: gateway credentials and global service quotas.

Two sections live in the :class:`~apps.core.models.SystemConfig` table:

* **payment_gateway** — which gateway is active and its credentials, so the
  SuperAdmin can switch ZarinPal ↔ IDPay (or to card-only) from the Mini App
  without touching ``.env`` or restarting gunicorn;
* **service_limits** — the global quotas: per-tier file size ceilings, the
  download/execution timeout and the API throughput cap.

Precedence for the gateway section is **database → environment → default**:
an explicit row wins (an empty field there means "cleared on purpose"), a
missing row falls back to the very same ``PAYMENT_*`` variables documented in
``.env.example``. Reads never raise — a configuration store that raises would
take the webhook down with it (the same rule ``apps.core.bot_settings`` obeys).

Gateway secrets (``merchant_id``, ``api_key``) are encrypted at rest using
Fernet symmetric encryption. The encryption key is derived from the
``SYSTEM_CONFIG_ENCRYPTION_KEY`` environment variable (must be 32 url-safe
base64-encoded bytes). If the key is not set, a warning is logged and the
secrets are stored in plaintext (legacy mode).
"""

from __future__ import annotations

import logging
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings as django_settings

logger = logging.getLogger(__name__)


class ConfigError(Exception):
    """Raised when a configuration payload fails validation."""


#: Section: active gateway + credentials.
GATEWAY_KEY = "payment_gateway"

#: Section: global service quotas.
LIMITS_KEY = "service_limits"

#: Gateway ids the codebase actually implements (``""`` → card-to-card only).
GATEWAY_CHOICES = ("", "zarinpal", "idpay")

#: Shape of the gateway section (database row merged over these).
GATEWAY_DEFAULTS: dict[str, object] = {
    "gateway": "",
    "merchant_id": "",
    "api_key": "",
    "sandbox": True,
}

#: Shape of the limits section. The free/basic file-processing ceiling is a
#: safety limit, not a subscription entitlement: every authenticated user may
#: process files up to this size.
LIMITS_DEFAULTS: dict[str, int] = {
    "max_file_bytes_free": 10 * 1024 * 1024,
    "max_file_bytes_pro": 20 * 1024 * 1024,
    "task_timeout_seconds": 60,
    "api_rate_per_minute": 120,
}

#: Inclusive bounds enforced by :func:`set_limits` (key → (min, max)).
LIMIT_BOUNDS: dict[str, tuple[int, int]] = {
    "max_file_bytes_free": (64 * 1024, 500 * 1024 * 1024),
    "max_file_bytes_pro": (64 * 1024, 500 * 1024 * 1024),
    "task_timeout_seconds": (5, 300),
    "api_rate_per_minute": (1, 10_000),
}

#: Values that count as "on" (the same strict set ``PAYMENT_SANDBOX`` uses).
_TRUTHY = {"1", "true", "yes", "on"}


#: Encryption key for gateway secrets (32 url-safe base64-encoded bytes).
#  If not set in production (DEBUG=False), the application will fail closed.
_ENCRYPTION_KEY: str | None = os.getenv("SYSTEM_CONFIG_ENCRYPTION_KEY")
_CIPHER: Fernet | None = None

if _ENCRYPTION_KEY:
    try:
        _CIPHER = Fernet(_ENCRYPTION_KEY.encode())
    except Exception as exc:  # pragma: no cover - invalid key format
        logger.error("Invalid SYSTEM_CONFIG_ENCRYPTION_KEY: %s", exc)
        _CIPHER = None
else:
    if getattr(django_settings, "DEBUG", True):
        logger.warning(
            "SYSTEM_CONFIG_ENCRYPTION_KEY not set; gateway secrets stored in plaintext (DEBUG mode)"
        )
        _CIPHER = None
    else:
        logger.error("SYSTEM_CONFIG_ENCRYPTION_KEY not set; refusing to start in production")
        raise ConfigError("SYSTEM_CONFIG_ENCRYPTION_KEY is required in production (DEBUG=False)")


def _encrypt(value: str) -> str:
    """Encrypt a string value, or return it unchanged if encryption is disabled."""
    if not _CIPHER or not value:
        return value
    return _CIPHER.encrypt(value.encode()).decode()


def _decrypt(value: str) -> str:
    """Decrypt a string value.

    Raises:
        ConfigError: If encryption is enabled but decryption fails (wrong key, corrupted data).
    """
    if not _CIPHER or not value:
        return value
    try:
        return _CIPHER.decrypt(value.encode()).decode()
    except InvalidToken as exc:
        logger.error("Decryption failed (wrong key or corrupted ciphertext): %s", exc)
        raise ConfigError("Decryption failed: invalid encryption key or corrupted data") from exc


class ConfigError(Exception):
    """Raised when a configuration payload fails validation."""


def _env_sandbox() -> bool:
    """Return the ``PAYMENT_SANDBOX`` environment value (default: on)."""
    return os.getenv("PAYMENT_SANDBOX", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


#: Secret keys that should be encrypted at rest.
_SECRET_KEYS = {"merchant_id", "api_key"}


def gateway_settings() -> dict[str, object]:
    """Return the effective gateway configuration.

    Returns:
        ``{"gateway", "merchant_id", "api_key", "sandbox"}`` — a database row
        wins when it exists, otherwise the ``.env`` values, otherwise defaults.
        Secret values are decrypted on read.
    """
    settings: dict[str, object] = {
        "gateway": os.getenv("PAYMENT_GATEWAY", "").strip().lower(),
        "merchant_id": os.getenv("ZARINPAL_MERCHANT_ID", "").strip(),
        "api_key": os.getenv("IDPAY_API_KEY", "").strip(),
        "sandbox": _env_sandbox(),
    }
    try:
        from .models import SystemConfig

        row = SystemConfig.get_section(GATEWAY_KEY)
    except Exception as exc:  # pragma: no cover - get_section already guards
        logger.warning("SystemConfig gateway unreadable (%s); using environment", exc)
        row = None
    if row is not None:
        for key in GATEWAY_DEFAULTS:
            if key in row:
                value = row[key]
                settings[key] = _decrypt(value) if key in _SECRET_KEYS else value
    return settings


def _as_bool(value: object) -> bool:
    """Coerce a JSON/form value to a strict boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def set_gateway(values: dict, *, updated_by: str = "") -> dict[str, object]:
    """Persist the gateway section (partial updates merge into the row).

    Only the keys actually sent are written: an untouched ``merchant_id``
    keeps falling back to the environment, so a partial panel edit can never
    shadow a ``.env`` credential that still works.

    Args:
        values: Any of ``gateway``/``merchant_id``/``api_key``/``sandbox``.
        updated_by: Admin id recorded as the author.

    Returns:
        The stored section as it now stands.

    Raises:
        ConfigError: On an unknown gateway id or a malformed payload.
    """
    from .models import SystemConfig

    unknown = set(values) - set(GATEWAY_DEFAULTS)
    if unknown:
        raise ConfigError(f"تنظیم ناشناخته: {', '.join(sorted(unknown))}")
    merged = dict(SystemConfig.get_section(GATEWAY_KEY) or {})
    for key, value in values.items():
        merged[key] = _encrypt(value) if key in _SECRET_KEYS else value
    if "gateway" in merged:
        gateway = str(merged["gateway"]).strip().lower()
        if gateway not in GATEWAY_CHOICES:
            raise ConfigError("درگاه باید zarinpal، idpay یا خالی (فقط کارت) باشد.")
        merged["gateway"] = gateway
    if "merchant_id" in merged:
        merged["merchant_id"] = str(merged["merchant_id"]).strip()[:255]
    if "api_key" in merged:
        merged["api_key"] = str(merged["api_key"]).strip()[:255]
    if "sandbox" in merged:
        merged["sandbox"] = _as_bool(merged["sandbox"])
    SystemConfig.set_section(GATEWAY_KEY, merged, updated_by=updated_by)
    logger.info(
        "SystemConfig gateway updated by %s (gateway=%s)",
        updated_by or "system",
        merged.get("gateway", ""),
    )
    # Return masked version for API responses
    return {k: (_decrypt(v) if k in _SECRET_KEYS else v) for k, v in merged.items()}


def service_limits() -> dict[str, int]:
    """Return the effective global service quotas.

    Returns:
        The stored section merged over :data:`LIMITS_DEFAULTS`; an unreadable
        table yields the defaults unchanged.
    """
    limits = dict(LIMITS_DEFAULTS)
    try:
        from .models import SystemConfig

        row = SystemConfig.get_section(LIMITS_KEY)
    except Exception as exc:  # pragma: no cover - get_section already guards
        logger.warning("SystemConfig limits unreadable (%s); using defaults", exc)
        row = None
    if row:
        for key, default in LIMITS_DEFAULTS.items():
            try:
                value = int(row.get(key, default))
            except (TypeError, ValueError):
                continue
            limits[key] = value
    return limits


def set_limits(values: dict, *, updated_by: str = "") -> dict[str, int]:
    """Persist the service-quota section after range validation.

    Args:
        values: Any of the keys in :data:`LIMITS_DEFAULTS`.
        updated_by: Admin id recorded as the author.

    Returns:
        The stored section as it now stands.

    Raises:
        ConfigError: On unknown keys or out-of-range values.
    """
    from .models import SystemConfig

    unknown = set(values) - set(LIMITS_DEFAULTS)
    if unknown:
        raise ConfigError(f"تنظیم ناشناخته: {', '.join(sorted(unknown))}")
    merged = dict(SystemConfig.get_section(LIMITS_KEY) or {})
    for key, raw in values.items():
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} باید عدد صحیح باشد.") from exc
        low, high = LIMIT_BOUNDS[key]
        if not low <= value <= high:
            raise ConfigError(f"{key} باید بین {low:,} و {high:,} باشد.")
        merged[key] = value
    SystemConfig.set_section(LIMITS_KEY, merged, updated_by=updated_by)
    logger.info("SystemConfig limits updated by %s", updated_by or "system")
    return merged


def mask_secret(value: str, keep: int = 4) -> str:
    """Mask a credential for display (``sk_live_abc…`` style).

    Args:
        value: The raw secret.
        keep: Number of trailing characters kept when the value is long.

    Returns:
        A masked string; empty input stays empty so "unset" reads as unset.
    """
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= keep * 2:
        return "•" * len(text)
    return f"{text[:keep]}{'•' * (len(text) - keep * 2)}{text[-keep:]}"


__all__ = [
    "GATEWAY_CHOICES",
    "GATEWAY_DEFAULTS",
    "GATEWAY_KEY",
    "LIMITS_DEFAULTS",
    "ConfigError",
    "gateway_settings",
    "mask_secret",
    "service_limits",
    "set_gateway",
    "set_limits",
]

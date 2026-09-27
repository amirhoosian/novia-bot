from config.feature_flags import FEATURE_FLAGS

from .bale import BaleConnector
from .base import PlatformConnector, PlatformConnectorError
from .rubika import RubikaConnector
from .telegram import TelegramConnector


def get_connector(platform: str) -> PlatformConnector:
    """Return a connector instance for the given platform.

    Args:
        platform: Platform key, e.g. ``bale``.

    Returns:
        A configured connector instance.

    Raises:
        PlatformConnectorError: If the platform is unknown or currently disabled.
    """
    normalized = platform.strip().lower()
    mapping: dict[str, type[PlatformConnector]] = {"bale": BaleConnector}
    # [DISABLED:TELEGRAM_RUBIKA] Connector classes stay in the codebase but are not
    # reachable while the flag is off. Re-enable: FEATURE_TELEGRAM_RUBIKA=true
    if FEATURE_FLAGS["TELEGRAM_RUBIKA"]:
        mapping.update(
            {
                "telegram": TelegramConnector,
                "rubika": RubikaConnector,
            }
        )
    connector_class = mapping.get(normalized)
    if not connector_class:
        raise PlatformConnectorError(f"Unsupported platform '{platform}'.")
    return connector_class()

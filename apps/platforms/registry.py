from .bale import BaleConnector
from .base import PlatformConnector, PlatformConnectorError
from .rubika import RubikaConnector
from .telegram import TelegramConnector


def get_connector(platform: str) -> PlatformConnector:
    normalized = platform.strip().lower()
    mapping: dict[str, type[PlatformConnector]] = {
        "telegram": TelegramConnector,
        "bale": BaleConnector,
        "rubika": RubikaConnector,
    }
    connector_class = mapping.get(normalized)
    if not connector_class:
        raise PlatformConnectorError(f"Unsupported platform '{platform}'.")
    return connector_class()

"""Fixtures for the support ticket tests."""

from __future__ import annotations

import pytest

from apps.support import commands as support_commands


@pytest.fixture(autouse=True)
def no_pending_state():
    """Nobody is composing between two tests (the store is in-memory)."""
    support_commands.clear_all()
    yield
    support_commands.clear_all()


@pytest.fixture
def box(monkeypatch):
    """Stub the connector, pin Telegram as the active platform and admin."""
    from unittest.mock import patch as _patch

    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TEST")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
    from tests.test_telegram_files import Box

    out = Box()
    with _patch("apps.platforms.registry.get_connector", return_value=out):
        with _patch("apps.platforms.telegram.TelegramConnector", return_value=out):
            from apps.bridge import commands as bridge_commands

            bridge_commands._COMMAND_HANDLERS.clear()
            yield out
            bridge_commands._COMMAND_HANDLERS.clear()

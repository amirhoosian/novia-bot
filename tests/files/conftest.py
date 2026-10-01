"""Fixtures for the file-tool tests."""

from unittest.mock import patch

import pytest

from apps.files.commands import PendingActionStore

from .helpers import OUTBOX, _StubConnector


@pytest.fixture(autouse=True)
def stub_connector():
    """Never touch the real Bale API from the file-tool tests."""
    OUTBOX.clear()
    stub = _StubConnector()
    with patch("apps.platforms.registry.get_connector", return_value=stub):
        yield stub


@pytest.fixture(autouse=True)
def clean_pending_store():
    """No tool a test armed may outlive it.

    The store is module-level, and a leftover ``summarize``/``extract`` state
    makes unrelated tests (the AI ones share the store) behave differently.
    """
    PendingActionStore.clear_all()
    yield
    PendingActionStore.clear_all()

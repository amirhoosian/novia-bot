"""Fixtures for the file-tool tests."""

from collections.abc import Iterator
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
def clean_pending_store(db) -> Iterator[None]:
    """No tool a test armed may outlive it.

    The store is a database row, so the fixture needs ``db``: without it
    pytest-django refuses the write and every file test would error here rather
    than in the code under test. A leftover ``summarize``/``extract`` state
    makes unrelated tests (the AI ones share the store) behave differently.
    """
    PendingActionStore.clear_all()
    yield
    PendingActionStore.clear_all()

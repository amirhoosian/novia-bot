"""Fixtures for the file-tool tests."""

from unittest.mock import patch

import pytest

from .helpers import OUTBOX, _StubConnector


@pytest.fixture(autouse=True)
def stub_connector():
    """Never touch the real Bale API from the file-tool tests."""
    OUTBOX.clear()
    stub = _StubConnector()
    with patch("apps.platforms.registry.get_connector", return_value=stub):
        yield stub

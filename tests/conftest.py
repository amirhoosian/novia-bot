"""Fixtures shared by every test module."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _progress_env(monkeypatch, tmp_path, settings):
    """Keep the real-time progress code quiet and its files inside ``tmp``.

    Three things a test must not inherit from another test:

    * the animator interval is stretched to an hour, so no background frame
      ever fires after a test finished (a test that wants a tick shortens it
      explicitly);
    * the per-chat edit rate limit is cleared, otherwise the first progress
      edit of a test could be swallowed by the previous test's timestamp;
    * ``MEDIA_ROOT`` points at a throw-away directory, so parked uploads and
      the file cache never litter the repository.
    """
    from apps.files import progress

    monkeypatch.setattr(progress, "ANIMATE_SECONDS", 3600.0)
    progress.reset_rate_limits()
    settings.MEDIA_ROOT = str(tmp_path / "media")
    # The throttle windows are process-global: without a reset a burst counted
    # by one test would refuse the next test's first request.
    from apps.core import ratelimit

    ratelimit.reset()
    yield
    progress.reset_rate_limits()
    ratelimit.reset()

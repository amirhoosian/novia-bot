"""Process-wide connection pooling for every ``requests`` call.

``requests.get`` / ``requests.post`` open a **new** ``Session`` per call and
close it right after, so every Telegram API call pays a fresh TCP + TLS
handshake (~100–200 ms to api.telegram.org) before a single byte of payload
moves. One file-tool run makes six to eight such calls (``getFile``, the
download, ``sendDocument``, the progress edits), which is where a large part
of the perceived lag comes from.

:func:`requests.api.request` looks the session factory up as
``requests.sessions.Session`` at *call time*, so replacing that one attribute
with a per-thread pooled factory keeps the whole ``requests`` API — and every
module and test that patches ``requests.get`` / ``requests.post`` — exactly as
it was, while connections are reused instead of rebuilt.

Thread safety
------------
``requests.Session`` is documented as not thread-safe, hence one session per
thread (``threading.local``). Gunicorn's sync workers are single-threaded, and
the few worker threads the bot spawns (the OCR variant pool, the progress
animator) each receive their own session on first use.

The adapter keeps requests' default ``max_retries=0``: a failed
``sendMessage`` must never be repeated behind the user's back.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

#: One process talks to a single host; these sizes are deliberately small.
POOL_CONNECTIONS = 8
POOL_MAXSIZE = 16

_ORIGINAL_SESSION: Any = None
_LOCAL = threading.local()
_INSTALLED = False


def _session_factory():
    """Return the pooled session of the current thread (created on demand).

    Returns:
        A :class:`requests.Session` whose connections are kept open until the
        thread dies. The first call builds it; later calls reuse it.
    """
    session = getattr(_LOCAL, "session", None)
    if session is None:
        from requests.adapters import HTTPAdapter

        session = _ORIGINAL_SESSION()
        adapter = HTTPAdapter(pool_connections=POOL_CONNECTIONS, pool_maxsize=POOL_MAXSIZE)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        # ``requests.api.request`` wraps the call in ``with Session():`` —
        # closing would throw the pooled connections away immediately.
        session.close = lambda: None
        _LOCAL.session = session
    return session


def install() -> bool:
    """Route ``requests.get`` / ``requests.post`` through pooled sessions.

    Idempotent and best-effort: when anything at all goes wrong the original
    factory stays in place, because a bot that works slowly is better than one
    that does not work at all.

    Returns:
        ``True`` when the pooling factory is in effect.
    """
    global _ORIGINAL_SESSION, _INSTALLED
    if _INSTALLED:
        return True
    try:
        import requests.sessions

        _ORIGINAL_SESSION = requests.sessions.Session
        requests.sessions.Session = _session_factory  # type: ignore[assignment,misc]
        _INSTALLED = True
        logger.debug("requests connection pooling installed")
    except Exception:  # pragma: no cover - only if requests is broken/absent
        logger.debug("Connection pooling could not be installed", exc_info=True)
        return False
    return True


def is_installed() -> bool:
    """Whether :func:`install` has replaced the session factory.

    Returns:
        ``True`` when calls are being pooled.
    """
    return _INSTALLED


__all__ = ["POOL_CONNECTIONS", "POOL_MAXSIZE", "install", "is_installed"]

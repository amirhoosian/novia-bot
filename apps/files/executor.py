"""Asynchronous execution of the file tools (flag ``FILE_TOOLS_SUITE``).

Every heavy tool (``/convert``, ``/ocr``, ``/merge``, ``/corrupt`` …) runs in
a small worker pool instead of the request thread, with two consequences the
webhook needs:

* **bounded concurrency** — a burst of conversions cannot spawn unbounded
  threads inside a gunicorn worker;
* **a hard deadline** — a run that outlives ``FILE_TOOL_TIMEOUT_SECONDS`` is
  reported to the user (as a normal tool error) instead of pinning the worker
  until gunicorn kills it.

The pool itself is process-local and thread-safe; tool functions are pure
byte-in/byte-out, so running them off the main thread is safe. Database and
platform calls stay on the request thread, which keeps SQLite/MySQL
connections single-threaded.
"""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from django.conf import settings

logger = logging.getLogger(__name__)

#: Workers shared by every tool run in this process.
_POOL: ThreadPoolExecutor | None = None

#: Default worker count when the setting is unusable.
DEFAULT_WORKERS = 4

#: Persian message of a run that outlived its deadline.
TIMEOUT_MESSAGE = "⏳ زمان اجرای این ابزار بیش از حد طول کشید؛ لطفاً فایل کوچک‌تری بفرستید."


def pool() -> ThreadPoolExecutor:
    """Return the shared executor, creating it on first use.

    Returns:
        The process-wide :class:`~concurrent.futures.ThreadPoolExecutor`.
    """
    global _POOL  # noqa: PLW0603 - one pool per process is the whole point
    if _POOL is None:
        workers = int(getattr(settings, "FILE_TOOL_WORKERS", DEFAULT_WORKERS) or DEFAULT_WORKERS)
        _POOL = ThreadPoolExecutor(
            max_workers=max(1, workers),
            thread_name_prefix="filetool",
        )
    return _POOL


def timeout_seconds() -> float:
    """Return the per-run deadline in seconds.

    Returns:
        ``FILE_TOOL_TIMEOUT_SECONDS`` (120 by default).
    """
    try:
        return float(getattr(settings, "FILE_TOOL_TIMEOUT_SECONDS", 120) or 120)
    except (TypeError, ValueError):  # pragma: no cover - a bad env value
        return 120.0


def submit(tool, action: str, data: bytes, filename: str = "", argument: str = "") -> Future:
    """Queue one tool run and hand the future back to the caller.

    Args:
        tool: The callable to run (normally
            :func:`apps.files.tools.run_file_action`), passed in so callers
            can substitute or wrap it.
        action: File action id (``convert``, ``ocr``, ``corrupt`` …).
        data: Source bytes.
        filename: Original file name.
        argument: Command argument (``/split 2``).

    Returns:
        The pending :class:`~concurrent.futures.Future`.
    """
    return pool().submit(tool, action, data, filename, argument)


def run_tool(tool, action: str, data: bytes, filename: str = "", argument: str = "") -> object:
    """Run one tool in the pool and wait for it, but never forever.

    Args:
        tool: The callable to run in the pool.
        action: File action id.
        data: Source bytes.
        filename: Original file name.
        argument: Command argument.

    Returns:
        The tool's :class:`~apps.files.services.FileResult`.

    Raises:
        FileToolError: When the run outlives :func:`timeout_seconds` (the pool
            keeps working in the background; the user simply gets its answer
            now).
        Exception: Whatever the tool itself raised, unchanged.
    """
    from .services import FileToolError

    future = submit(tool, action, data, filename, argument)
    try:
        return future.result(timeout=timeout_seconds())
    except FutureTimeout:
        future.cancel()
        logger.warning("Tool %s on %s timed out", action, filename)
        raise FileToolError(TIMEOUT_MESSAGE) from None


def shutdown() -> None:
    """Dispose of the pool (tests and process shutdown)."""
    global _POOL  # noqa: PLW0603 - mirrors the lazy creation in :func:`pool`
    if _POOL is not None:
        _POOL.shutdown(wait=False, cancel_futures=True)
        _POOL = None


__all__ = [
    "DEFAULT_WORKERS",
    "TIMEOUT_MESSAGE",
    "pool",
    "run_tool",
    "shutdown",
    "submit",
    "timeout_seconds",
]

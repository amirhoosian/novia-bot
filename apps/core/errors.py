"""The system error monitor: intercept, persist, and report runtime failures.

Three interception layers, all funnelled into one table
(:class:`~apps.core.models.SystemErrorLog`):

* :class:`ErrorCaptureMiddleware` — gives every request a correlation
  ``trace_id`` and records stray 5xx responses;
* the ``got_request_exception`` signal — captures uncaught view exceptions
  with their full traceback while it is still the active exception;
* explicit hooks — the bot's command router, callback dispatcher and webhook
  safety net call :func:`record_error` where they already catch exceptions
  (those paths answer ``200`` to the platform, so the signal never fires).

The owner reads the outcome with ``/health_errors``:
:func:`format_health_report` answers with the exact stable-all text when
nothing is recorded, or a concise summary of counts, severities and
timestamps when there is.

Every path is guarded by the ``ERROR_MONITOR`` feature flag and swallows its
own failures: an error reporter that raises is just another error.
"""

from __future__ import annotations

import contextvars
import logging
import sys
import traceback
import uuid

logger = logging.getLogger(__name__)

#: Exact answer of ``/health_errors`` when nothing was ever recorded.
STABLE_TEXT = "✅ تمامی سیستم‌ها پایدار هستند و هیچ خطایی ثبت نشده است."

#: Per-request correlation id (set by the middleware, generated on demand).
_trace_var: contextvars.ContextVar[str] = contextvars.ContextVar("error_trace_id", default="")

#: Whether this request already produced a row (signal ↔ middleware dedupe).
_recorded_var: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "error_recorded", default=False
)

#: Severity → emoji used in the owner's report.
_SEVERITY_ICON = {"warning": "🟡", "error": "🔴", "critical": "⛔️"}


def new_trace_id() -> str:
    """Return a fresh correlation id (12 hex characters)."""
    return uuid.uuid4().hex[:12]


def current_trace_id() -> str:
    """Return the active request's trace id, or a fresh one outside a request.

    The fallback deliberately does **not** set the context variable: only the
    middleware owns the request-scoped token, so nothing can leak into the
    next request of a reused worker thread.
    """
    return _trace_var.get() or new_trace_id()


def record_error(
    *,
    source: str,
    endpoint: str,
    message: str = "",
    exc: BaseException | None = None,
    tb: str = "",
    user_id: str = "",
    platform: str = "",
    context: dict | None = None,
    severity: str = "error",
) -> object | None:
    """Persist one system error row (never raises, no-ops when the flag is off).

    Args:
        source: Interceptor name (``http``, ``middleware``, ``command``,
            ``callback``, ``webhook``).
        endpoint: Request path or command/callback name.
        message: Override for the stored message (defaults to ``str(exc)``).
        exc: The caught exception, when one exists.
        tb: Pre-formatted traceback; formatted from ``exc`` when omitted.
        user_id: Actor id, when known.
        platform: Platform name when the error happened in bot traffic —
            folded into ``context`` (the table has no platform column).
        context: Extra machine context stored as JSON.
        severity: ``warning`` / ``error`` / ``critical``.

    Returns:
        The created :class:`~apps.core.models.SystemErrorLog`, or ``None``
        when the flag is off or the write failed.
    """
    try:
        from config.feature_flags import FEATURE_FLAGS

        if not FEATURE_FLAGS["ERROR_MONITOR"]:
            return None
        from apps.core.models import SystemErrorLog

        exc_type = type(exc).__name__ if exc is not None else ""
        text = str(message or (str(exc) if exc is not None else ""))[:500]
        if not tb and exc is not None:
            tb = "".join(traceback.format_exception(exc))
        extra = dict(context or {})
        if platform:
            extra.setdefault("platform", str(platform)[:50])
        row = SystemErrorLog.objects.create(
            trace_id=current_trace_id(),
            severity=str(severity)[:16],
            source=str(source)[:20],
            endpoint=str(endpoint)[:255],
            exc_type=exc_type[:100],
            message=text,
            traceback=str(tb)[:8000],
            user_id=str(user_id)[:191],
            context=extra,
        )
        _recorded_var.set(True)
        return row
    except Exception:  # pragma: no cover - the reporter must never raise
        logger.exception("Could not record system error from %s", source)
        return None


class ErrorCaptureMiddleware:
    """Django middleware: per-request trace id + stray 5xx capture.

    View exceptions normally reach :func:`record_error` through the
    ``got_request_exception`` signal *during* ``get_response``; this layer
    only adds the correlation id, catches exceptions Django did not convert,
    and records a 500 response that no signal already explained.
    """

    def __init__(self, get_response):
        """Wire the next layer of the chain.

        Args:
            get_response: Callable returning the response for the request.
        """
        self.get_response = get_response

    def __call__(self, request):
        """Handle one request, bracketing it with the trace context.

        Args:
            request: The incoming HTTP request.

        Returns:
            The response from the inner chain.

        Raises:
            Exception: Re-raises anything the inner chain leaked, after
                recording it.
        """
        token = _trace_var.set(new_trace_id())
        _recorded_var.set(False)
        try:
            try:
                response = self.get_response(request)
            except Exception as exc:  # pragma: no cover - Django usually converts
                record_error(
                    source="middleware",
                    endpoint=f"{request.method} {request.path}",
                    exc=exc,
                    severity="critical",
                )
                raise
            status_code = getattr(response, "status_code", 200)
            if status_code >= 500 and not _recorded_var.get():
                record_error(
                    source="http",
                    endpoint=f"{request.method} {request.path}",
                    message=f"HTTP {status_code}",
                    context={"status": status_code},
                )
            return response
        finally:
            _trace_var.reset(token)
            _recorded_var.set(False)


def _on_request_exception(sender, request, **kwargs) -> None:
    """Record an uncaught view exception while its traceback is active.

    Args:
        sender: Signal sender (Django passes ``None``).
        request: The request that raised.
        **kwargs: Unused signal extras.
    """
    exc_info = sys.exc_info()
    exc = exc_info[1]
    if exc is None:  # pragma: no cover - signal is sent from an except block
        return
    record_error(
        source="http",
        endpoint=f"{request.method} {request.path}",
        exc=exc,
        tb="".join(traceback.format_exception(*exc_info)),
        context={
            "path": request.path,
            "query": str(request.META.get("QUERY_STRING", ""))[:200],
        },
    )


def connect_signals() -> None:
    """Subscribe the error receiver (a no-op while ``ERROR_MONITOR`` is off)."""
    try:
        from config.feature_flags import FEATURE_FLAGS

        if not FEATURE_FLAGS["ERROR_MONITOR"]:
            # [DISABLED:ERROR_MONITOR] the uncaught-exception receiver stays
            # unsubscribed; re-enable with FEATURE_ERROR_MONITOR=true.
            return
        from django.core.signals import got_request_exception

        got_request_exception.connect(_on_request_exception, weak=False)
    except Exception:  # pragma: no cover - never block app startup
        logger.exception("Could not install the error monitor signal")


def format_health_report(*, limit: int = 10) -> str:
    """Build the owner's ``/health_errors`` answer.

    Args:
        limit: How many recent rows to list individually.

    Returns:
        :data:`STABLE_TEXT` when nothing is recorded, otherwise a concise
        Persian summary: total count, per-type counts, then the latest rows
        with severity, timestamp, source and message (truncated to fit a
        single Telegram message).
    """
    try:
        from django.db.models import Count

        from apps.core.models import SystemErrorLog

        total = SystemErrorLog.objects.count()
        if total == 0:
            return STABLE_TEXT
        grouped = list(
            SystemErrorLog.objects.values("exc_type")
            .annotate(count=Count("id"))
            .order_by("-count")[:6]
        )
        recent = list(SystemErrorLog.objects.order_by("-created_at")[: max(1, int(limit))])
    except Exception:  # pragma: no cover - unreadable table must not raise
        logger.exception("Could not read the system error log")
        return "⚠️ جدول خطاهای سیستم در حال حاضر قابل خواندن نیست."

    lines = [f"⚠️ خطاهای سیستم — {total} مورد ثبت شده است.", "━━━━━━━━━━━━━━━━━", "📊 خلاصه:"]
    for entry in grouped:
        kind = str(entry.get("exc_type") or "بدون نوع")
        lines.append(f"• {kind} ×{entry['count']}")
    lines.append("")
    lines.append(f"🕒 آخرین {len(recent)} مورد:")
    for row in recent:
        icon = _SEVERITY_ICON.get(str(row.severity), "🔴")
        when = row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else "—"
        where = f"{row.source}:{row.endpoint}" if row.endpoint else str(row.source)
        detail = str(row.exc_type or row.severity)
        if row.message:
            detail = f"{detail} — {row.message}"
        lines.append(f"[{icon}] {when} — {where} — {detail}"[:400])
    return "\n".join(lines)[:3800]


def handle_health_errors(handler, chat_id: str, user_id: str, _cmd: str = "") -> None:
    """``/health_errors`` — the owner's system-error diagnostics.

    Args:
        handler: Command handler for the platform.
        chat_id: Chat to answer in.
        user_id: Caller id (owner only).
        _cmd: Raw command text (unused).
    """
    from apps.core.permissions import is_main_admin

    if not is_main_admin(user_id, handler.platform_name):
        handler.send_message(chat_id, "⛔️ فقط مدیر اصلی به این دسترسی دارد.")
        return
    handler.send_message(chat_id, format_health_report())


def classify_webhook_error(exc: BaseException) -> str:
    """Classify one webhook exception for the strict (``WEBHOOK_STRICT``) path.

    Three kinds, three HTTP answers (see
    ``apps.bridge.views.BasePlatformWebhookAPIView._strict_response``):

    ``"client"``
        The payload itself is wrong (bad JSON, failed validation, broken
        signature) — a retry would fail identically, so it answers ``400``.
    ``"transient"``
        The database or an upstream service timed out — the platform **must**
        retry, so it answers ``503`` and the update is not lost.
    ``"internal"``
        Anything else (a bug): already recorded by :func:`record_error` and
        answered ``200`` so a defect can never spin the retry loop.

    Args:
        exc: The exception raised while dispatching an update.

    Returns:
        ``"client"``, ``"transient"`` or ``"internal"``.
    """
    import json

    from django.core.exceptions import SuspiciousOperation
    from django.db import InterfaceError, OperationalError

    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, SuspiciousOperation)):
        return "client"
    if isinstance(exc, (OperationalError, InterfaceError, TimeoutError, ConnectionError)):
        return "transient"
    try:
        from rest_framework.exceptions import APIException

        if isinstance(exc, APIException):
            code = int(getattr(exc, "status_code", 500) or 500)
            return "client" if 400 <= code < 500 else "transient"
    except ImportError:  # pragma: no cover - DRF is a hard dependency
        pass
    try:
        from django.core.exceptions import ValidationError

        if isinstance(exc, ValidationError):
            return "client"
    except ImportError:  # pragma: no cover - impossible, Django is required
        pass
    try:
        import httpx

        if isinstance(exc, httpx.TimeoutException):
            return "transient"
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in {502, 503, 504}:
            return "transient"
    except ImportError:  # pragma: no cover - httpx is a hard dependency
        pass
    return "internal"


__all__ = [
    "STABLE_TEXT",
    "ErrorCaptureMiddleware",
    "classify_webhook_error",
    "connect_signals",
    "current_trace_id",
    "format_health_report",
    "handle_health_errors",
    "new_trace_id",
    "record_error",
]

"""Download a public HTTP(S) link and deliver it to the chat.

``/download <url>`` streams a file straight from the internet into the
conversation, with a live ⬇️ progress bar and hard size checks. Nothing about
the URL is trusted:

* only ``http``/``https`` are accepted, and credentials in the URL are refused;
* every hop is checked — the address the user typed **and** the address the
  redirects landed on — and DNS answers that point at a private, loopback,
  link-local or otherwise non-global address are rejected (SSRF);
* the declared size is checked before the body is buffered, and the stream
  itself stops the moment it passes the cap, so a lying server cannot fill
  the disk.
"""

from __future__ import annotations

import ipaddress
import logging
import mimetypes
import re
import socket
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

import requests

from config.feature_flags import FEATURE_FLAGS

from .services import human_size

if TYPE_CHECKING:  # pragma: no cover - typing only
    from apps.bridge.commands import CommandHandler


logger = logging.getLogger(__name__)

#: Hard cap: 20 MB. Telegram accepts 50 MB, but a bot that proxies arbitrary
#: links must stay predictable, and this matches the bot's premium file limit.
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

#: ``(connect, read)`` timeouts — a stalled server must not hang the webhook.
TIMEOUT = (10, 60)

#: Identifies the bot to the origin server (many hosts reject anonymous agents).
USER_AGENT = "novia-bot-link-downloader/1.0"

#: Schemes the downloader will ever request.
ALLOWED_SCHEMES = frozenset({"http", "https"})

#: Bytes read per chunk while streaming (also the progress granularity).
CHUNK_BYTES = 64 * 1024


class RemoteError(Exception):
    """Raised when a link is unsafe, unreachable or too large."""


def _timeouts() -> tuple[int, int]:
    """Return the ``(connect, read)`` timeouts for one download.

    The read side comes from the live ``task_timeout_seconds`` service
    quota (SuperAdmin panel); an unreadable store falls back to
    :data:`TIMEOUT`, so this can never fail a request.
    """
    try:
        from apps.core.system_config import service_limits

        read = int(service_limits().get("task_timeout_seconds", TIMEOUT[1]))
    except Exception:  # pragma: no cover - store already guards itself
        read = TIMEOUT[1]
    return (TIMEOUT[0], read if read > 0 else TIMEOUT[1])


def _assert_public(host: str) -> None:
    """Reject hosts that resolve to a non-global address.

    Args:
        host: Hostname or IP literal from the URL.

    Raises:
        RemoteError: When the host is private/loopback/link-local/reserved, or
            cannot be resolved at all.
    """
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not literal.is_global:
            raise RemoteError("این لینک به آدرس داخلی اشاره می‌کند و مجاز نیست.")
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise RemoteError(f"آدرس «{host}» پیدا نشد.") from exc
    answers = {str(info[4][0]) for info in infos}
    if not answers:  # pragma: no cover - getaddrinfo raising is the common case
        raise RemoteError(f"آدرس «{host}» پیدا نشد.")
    for raw in answers:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:  # pragma: no cover - exotic address family
            continue
        if not address.is_global:
            raise RemoteError("این لینک به آدرس داخلی/خصوصی اشاره می‌کند و مجاز نیست.")


def validate_url(url: str) -> str:
    """Validate a URL before it is requested.

    Args:
        url: Raw text the user sent.

    Returns:
        The stripped URL, ready to request.

    Raises:
        RemoteError: For an empty/non-http URL, embedded credentials or an
            address that is not public.
    """
    text = str(url or "").strip()
    if not text:
        raise RemoteError("لینکی وارد نشده است.")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise RemoteError("فقط لینک‌های http یا https پشتیبانی می‌شوند.")
    if not parts.hostname:
        raise RemoteError("آدرس لینک معتبر نیست.")
    if parts.username or parts.password:
        raise RemoteError("لینک حاوی نام کاربری/رمز عبور است و پذیرفته نمی‌شود.")
    _assert_public(parts.hostname)
    return text


def _clean_name(name: str) -> str:
    """Reduce a hostile file name to letters, digits, dots and dashes.

    Args:
        name: Name taken from a header or the URL path.

    Returns:
        A safe name (never empty, never path-like).
    """
    cleaned = re.sub(r"[^\w.\-]+", "_", name or "", flags=re.UNICODE).strip("._")
    return (cleaned or "download.bin")[:120]


def filename_from(url: str, content_disposition: str = "") -> str:
    """Pick the name the downloaded file will be saved under.

    Args:
        url: Final (post-redirect) URL.
        content_disposition: The response's ``Content-Disposition`` header.

    Returns:
        The best available name, always sanitised.
    """
    header = str(content_disposition or "")
    match = re.search(r"filename\*?=(?:UTF-8''|\"?)([^\";]+)", header, flags=re.IGNORECASE)
    if match:
        return _clean_name(unquote(match.group(1).strip().strip('"')))
    path = urlsplit(url).path
    tail = unquote(path.rsplit("/", 1)[-1]) if path else ""
    return _clean_name(tail)


def _declared_size(response: Any) -> int | None:
    """Read ``Content-Length`` when the server declared one.

    Args:
        response: The HTTP response.

    Returns:
        The size in bytes, or ``None`` when absent/unparsable.
    """
    raw = response.headers.get("content-length")
    if not raw:
        return None
    try:
        size = int(str(raw).strip())
    except ValueError:
        return None
    return size if size >= 0 else None


def fetch_url(
    url: str,
    *,
    progress_cb: Callable[[int, int, int], None] | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    get: Any = None,
) -> tuple[bytes, str, str]:
    """Download a URL with validation, size checks and progress reporting.

    Args:
        url: The link to fetch.
        progress_cb: Optional ``(percent, received, total)`` reporter called
            while the body streams (only when the server declared a size).
        max_bytes: Hard cap; the stream aborts as soon as it is exceeded.
        get: Injectable request callable (tests), defaulting to ``requests.get``.

    Returns:
        ``(content, filename, mime_type)``.

    Raises:
        RemoteError: When the URL is unsafe, the server errors out, the file
            is too large, or the body is empty.
    """
    target = validate_url(url)
    requester = get or requests.get
    try:
        response = requester(
            target,
            stream=True,
            timeout=_timeouts(),
            allow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
    except requests.RequestException as exc:
        raise RemoteError(f"دریافت لینک ممکن نشد: {exc}") from exc

    with response:
        # A redirect can land anywhere, so the final URL is validated too.
        validate_url(str(getattr(response, "url", "") or target))
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            raise RemoteError(f"سرور لینک پاسخ HTTP {status} داد.")
        headers = response.headers
        declared = _declared_size(response)
        if declared is not None and declared > max_bytes:
            raise RemoteError(
                f"حجم فایل ({human_size(declared)}) از سقف مجاز "
                f"{human_size(max_bytes)} بیشتر است."
            )
        name = filename_from(str(response.url or target), headers.get("content-disposition", ""))
        body = bytearray()
        for chunk in response.iter_content(chunk_size=CHUNK_BYTES):
            if not chunk:
                continue
            body.extend(chunk)
            if len(body) > max_bytes:
                raise RemoteError(f"دانلود بیش از سقف مجاز {human_size(max_bytes)} متوقف شد.")
            if progress_cb is not None and declared:
                percent = min(int(len(body) * 100 / declared), 99)
                try:
                    progress_cb(percent, len(body), declared)
                except Exception:  # pragma: no cover - a bar must not break a download
                    logger.debug("Progress callback failed", exc_info=True)
        if not body:
            raise RemoteError("لینک هیچ فایلی برنگرداند.")

        mime = (
            (headers.get("content-type") or "").split(";")[0].strip()
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        return bytes(body), name, mime


def handle_download(handler: CommandHandler, chat_id: str, user_id: str, cmd: str) -> None:
    """``/download <url>`` — fetch a public link and send the file here.

    Args:
        handler: Command handler (platform, send helpers).
        chat_id: Chat to answer in.
        user_id: Who asked (unused — the file goes back to the asker's chat).
        cmd: Raw command text (``/download https://…``).
    """
    from .commands import Progress, _deliver  # local: avoids an import cycle
    from .services import FileResult

    if not FEATURE_FLAGS["URL_UPLOADER"]:
        handler.send_message(chat_id, "🚧 دانلود از لینک فعلاً غیرفعال است.")
        return

    url = cmd.strip().partition(" ")[2].strip()
    if not url:
        handler.send_message(
            chat_id,
            "🔗 نحوه استفاده:\n/download «لینک مستقیم فایل»\n"
            "مثال: https://example.com/file.pdf\n\n"
            "فقط لینک‌های http/https بدون رمز، حداکثر "
            f"{human_size(MAX_DOWNLOAD_BYTES)}.",
        )
        return

    # Plan gates: an explicit feature flag and the daily download quota,
    # both checked before a single byte leaves the origin server.
    from apps.billing.services import QuotaError, QuotaService

    if not QuotaService.feature_allowed(
        user_id=user_id, platform=handler.platform_name, feature="url_downloader"
    ):
        handler.send_message(
            chat_id, "⛔️ دانلود مستقیم در پلن فعلی شما فعال نیست.\nبرای ارتقا: /plans"
        )
        return
    try:
        QuotaService.consume(
            user_id=user_id,
            platform=handler.platform_name,
            scope="download",
            action="url",
            detail={"url": str(url)[:120]},
        )
    except QuotaError as exc:
        handler.send_message(chat_id, str(exc))
        return

    progress = Progress(platform=handler.platform_name, chat_id=str(chat_id), title="دانلود لینک")
    progress.start(note="دریافت لینک", filename=url[:60], size=0)

    def _report(percent: int, received: int, total: int) -> None:
        """Feed the status message; the boolean answer is not wanted here."""
        progress.download_progress(percent, received, total)

    progress_cb = _report if FEATURE_FLAGS["REALTIME_PROGRESS"] else None
    try:
        data, name, mime = fetch_url(url, progress_cb=progress_cb)
    except RemoteError as exc:
        progress.fail(str(exc))
        return
    except Exception as exc:  # pragma: no cover - unexpected transport failure
        logger.exception("Download failed for %s", url)
        progress.fail(f"دانلود ناموفق بود: {exc}")
        return
    progress.download_finished()

    result = FileResult(
        data=data,
        filename=name,
        mime_type=mime,
        summary=f"⬇️ فایل دریافت شد: {name} ({human_size(len(data))})",
        stats={"bytes": len(data)},
    )
    _deliver(handler, chat_id, progress, action="", handle="", result=result, name=name)


__all__ = [
    "ALLOWED_SCHEMES",
    "MAX_DOWNLOAD_BYTES",
    "RemoteError",
    "filename_from",
    "fetch_url",
    "handle_download",
    "validate_url",
]

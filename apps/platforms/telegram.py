"""Telegram connector — the primary platform.

Telegram's Bot API has the same wire format Bale copied, so the methods here
mirror :mod:`apps.platforms.bale` one-for-one. The two extra Telegram pieces
are the webhook introspection methods (``getWebhookInfo`` /
``deleteWebhook``) and the dedicated document/photo senders.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from copy import deepcopy

import requests

from .bale import build_inline_markup
from .base import PlatformConnector, PlatformConnectorError, PlatformFile
from .html_safe import find_unsafe_tags, sanitize_html

logger = logging.getLogger(__name__)

_DANGER_WORDS = (
    "reject",
    "cancel",
    "delete",
    "purge",
    "clear",
    "remove",
    "close",
    "رد",
    "لغو",
    "انصراف",
    "حذف",
    "پاک کردن",
    "پاکسازی",
    "بستن",
    "خروج",
    "نه",
)
_SUCCESS_WORDS = (
    "approve",
    "accept",
    "confirm",
    "activate",
    "submit",
    "save",
    "تایید",
    "قبول",
    "فعال",
    "ثبت",
    "ارسال",
    "ذخیره",
    "بله",
)


def _button_style(button: dict) -> str:
    """Return a Telegram Bot API button style for clear semantic actions."""
    text = unicodedata.normalize("NFKC", str(button.get("text", ""))).casefold()
    text = text.replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    callback = str(button.get("callback_data", "")).casefold()
    tokens = set(re.split(r"[^a-z0-9]+", callback))

    if any(word in text for word in _DANGER_WORDS) or tokens.intersection(
        {"reject", "no", "cancel", "delete", "purge", "clear", "remove", "close"}
    ):
        return "danger"
    if any(word in text for word in _SUCCESS_WORDS) or tokens.intersection(
        {"approve", "accept", "confirm", "ok", "yes", "activate", "submit", "save"}
    ):
        return "success"
    if (
        "منوی اصلی" in text
        or "پنل مدیریت" in text
        or tokens.intersection({"home", "buy", "pay", "start"})
        or any(word in text for word in ("main menu", "admin panel", "purchase", "payment"))
        or any(word in text for word in ("خرید", "پرداخت", "ادامه", "شروع"))
    ):
        return "primary"
    return ""


def _style_keyboard_markup(markup: dict) -> dict:
    """Copy keyboard markup and add semantic styles for Telegram only."""
    styled = deepcopy(markup)
    for key in ("inline_keyboard", "keyboard"):
        rows = styled.get(key)
        if not isinstance(rows, list):
            continue
        for row_index, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            styled_row = []
            for button in row:
                if isinstance(button, str):
                    button = {"text": button}
                if isinstance(button, dict):
                    style = _button_style(button)
                    if style and "style" not in button:
                        button["style"] = style
                styled_row.append(button)
            rows[row_index] = styled_row
    return styled


def escape_html(text: str) -> str:
    """Escape a string for Telegram's HTML parse mode.

    Dynamic text (usernames, plan titles, card numbers) must be escaped before
    it is embedded in marked-up copy, otherwise ``<`` or ``&`` makes Telegram
    reject the whole message with *Bad Request*.

    Args:
        text: Raw text.

    Returns:
        The text with ``&``, ``<`` and ``>`` replaced by entities.
    """
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _describe(response) -> str:
    """Extract Telegram's own error text from a failed response.

    Args:
        response: The failed ``requests`` response.

    Returns:
        The ``description`` field when the body is JSON, else the raw text.
    """
    try:
        data = response.json()
    except ValueError:
        return (response.text or "<empty body>")[:500]
    if isinstance(data, dict):
        return str(data.get("description") or data.get("error_code") or data)[:500]
    return str(data)[:500]


def _summarise(body: dict) -> str:
    """Render the request payload compactly, with the token never involved.

    Args:
        body: The JSON body that was sent.

    Returns:
        A short ``key=value`` summary safe to put in a log line.
    """
    parts = []
    for key in ("chat_id", "parse_mode", "reply_markup", "text"):
        if key not in body:
            continue
        value = body[key]
        if key == "text":
            value = f"{len(str(value))} chars"
        parts.append(f"{key}={str(value)[:120]}")
    return ", ".join(parts) or "<empty payload>"


class TelegramConnector(PlatformConnector):
    platform_name = "telegram"

    def __init__(self, timeout_seconds: int = 30):
        self.timeout_seconds = timeout_seconds
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.api_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org")
        if not self.bot_token:
            raise PlatformConnectorError("Missing TELEGRAM_BOT_TOKEN.")
        self.api_base = self.api_base.rstrip("/")
        self.bot_api_url = f"{self.api_base}/bot{self.bot_token}"
        self.file_api_url = f"{self.api_base}/file/bot{self.bot_token}"

    # --- low-level helpers -------------------------------------------------

    #: Telegram renders our copy (it contains <b> tags) as HTML.
    parse_mode = "HTML"

    def _prepare(self, method: str, body: dict) -> dict:
        """Default the parse mode and neutralise tags Telegram refuses.

        Telegram only understands a handful of HTML tags, so a stray
        placeholder such as ``<شناسه>`` in our copy would fail the *whole*
        message with *can't parse entities*. Whitelisted tags stay verbatim;
        everything else becomes literal text instead of a rejected request.

        Args:
            method: Bot API method name, used for the warning log line.
            body: JSON body about to be posted.

        Returns:
            The same body, ready to send.
        """
        if self.parse_mode and "text" in body and "parse_mode" not in body:
            body["parse_mode"] = self.parse_mode
        text = body.get("text")
        if body.get("parse_mode") == "HTML" and isinstance(text, str):
            unsafe = find_unsafe_tags(text)
            if unsafe:
                logger.warning(
                    "%s carries HTML Telegram would reject, escaping: %s",
                    method,
                    ", ".join(dict.fromkeys(unsafe))[:200],
                )
                body["text"] = sanitize_html(text)
        return body

    def _post(self, method: str, payload: dict) -> dict:
        """POST to a Bot API method and return the ``result``.

        Args:
            method: Bot API method name, e.g. ``sendMessage``.
            payload: JSON body.

        Returns:
            The ``result`` value (a dict for most methods).

        Raises:
            PlatformConnectorError: If Telegram reports ``ok: false``.
        """
        body = self._prepare(method, dict(payload))
        response = requests.post(
            f"{self.bot_api_url}/{method}", json=body, timeout=self.timeout_seconds
        )
        if not response.ok:
            # raise_for_status() would throw away the body, and the body holds
            # Telegram's actual reason ("chat not found", "can't parse
            # entities", ...). Keep it, and include what we sent.
            raise PlatformConnectorError(
                f"Telegram rejected {method}: HTTP {response.status_code} "
                f"{_describe(response)} | sent: {_summarise(body)}"
            ) from requests.HTTPError(response=response)
        payload_json = response.json()
        if not payload_json.get("ok"):
            # Surface Telegram's own reason; a rejected markup is otherwise silent.
            raise PlatformConnectorError(
                f"Telegram rejected {method}: "
                f"{payload_json.get('description', 'unknown error')}"
            )
        self._validate_json_response(payload_json)
        result = payload_json.get("result", {})
        return result if isinstance(result, (dict, list)) else {}

    def _post_raw(self, method: str, payload: dict):
        """POST to a Bot API method and return the untouched ``result``.

        Some methods (``setWebhook``, ``deleteWebhook``) return a bare boolean,
        which must not be coerced to an empty dict.

        Args:
            method: Bot API method name.
            payload: JSON body.

        Returns:
            The raw ``result`` value.
        """
        body = self._prepare(method, dict(payload))
        response = requests.post(
            f"{self.bot_api_url}/{method}", json=body, timeout=self.timeout_seconds
        )
        if not response.ok:
            raise PlatformConnectorError(
                f"Telegram rejected {method}: HTTP {response.status_code} "
                f"{_describe(response)} | sent: {_summarise(body)}"
            ) from requests.HTTPError(response=response)
        body_json = response.json()
        if not body_json.get("ok"):
            raise PlatformConnectorError(
                f"Telegram rejected {method}: " f"{body_json.get('description', 'unknown error')}"
            )
        self._validate_json_response(body_json)
        return body_json.get("result", False)

    def _get(self, method: str, params: dict | None = None) -> dict:
        """GET a Bot API method and return the ``result``.

        Args:
            method: Bot API method name.
            params: Query string parameters.

        Returns:
            The ``result`` value.
        """
        response = requests.get(
            f"{self.bot_api_url}/{method}", params=params or {}, timeout=self.timeout_seconds
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("ok"):
            raise PlatformConnectorError(
                f"Telegram rejected {method}: {body.get('description', 'unknown error')}"
            )
        self._validate_json_response(body)
        result = body.get("result", {})
        return result if isinstance(result, (dict, list)) else {}

    # --- files -------------------------------------------------------------

    #: Chunk size used while streaming a download (64 KB).
    STREAM_CHUNK = 64 * 1024

    def download_file(
        self, file_ref: str, progress_cb=None, max_bytes: int | None = None
    ) -> PlatformFile:
        """Download a file previously sent to the bot.

        Args:
            file_ref: Telegram ``file_id``.
            progress_cb: Optional ``(percent, received, total)`` callback. When
                it is given, the body is streamed in 64 KB chunks and the
                callback fires whenever the download crosses a 10 % boundary —
                that is what the live ⬇️ progress bar is built on. Without a
                callback the body is read in one go.
            max_bytes: Optional hard ceiling applied while streaming.

        Returns:
            The downloaded :class:`PlatformFile`.

        Raises:
            PlatformConnectorError: If Telegram returns no ``file_path``.
        """
        result = self._get("getFile", {"file_id": file_ref})
        file_path = result.get("file_path")
        if not file_path:
            raise PlatformConnectorError("Telegram getFile returned no file_path.")
        url = f"{self.file_api_url}/{file_path}"
        if max_bytes is not None:
            callback = progress_cb or (lambda _percent, _received, _total: None)
            content, response = self._stream(url, callback, max_bytes=max_bytes)
        elif progress_cb is None:
            response = requests.get(url, timeout=self.timeout_seconds)
            response.raise_for_status()
            content = response.content
        else:
            content, response = self._stream(url, progress_cb)
        filename = self._extract_filename(file_ref, file_path=file_path)
        return PlatformFile(
            content=content,
            filename=filename,
            mime_type=self._get_mime_type_from_response(response),
        )

    def _stream(
        self, url: str, progress_cb, *, max_bytes: int | None = None
    ) -> tuple[bytes, requests.Response]:
        """Read a URL chunk by chunk, reporting every 10 % of the download.

        Args:
            url: Direct file URL returned by ``getFile``.
            progress_cb: ``(percent, received, total)`` reporter.
            max_bytes: Optional hard ceiling for received bytes.

        Returns:
            ``(body, the streaming response it came from)``.
        """
        response = requests.get(url, timeout=self.timeout_seconds, stream=True)
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        if max_bytes is not None and total > max_bytes:
            raise PlatformConnectorError("دانلود فایل از سقف اندازه مجاز بیشتر است.")
        buffer = bytearray()
        received = 0
        bucket = -1
        for chunk in response.iter_content(chunk_size=self.STREAM_CHUNK):
            if not chunk:
                continue
            if max_bytes is not None and received + len(chunk) > max_bytes:
                raise PlatformConnectorError("دانلود فایل از سقف اندازه مجاز بیشتر است.")
            buffer.extend(chunk)
            received += len(chunk)
            if not total:
                continue
            percent = min(100, int(received * 100 / total))
            if percent // 10 != bucket:
                bucket = percent // 10
                progress_cb(percent, received, total)
        if bucket < 10:
            # Finish the bar (also the only update when the size is unknown).
            progress_cb(100, received, total or received)
        return bytes(buffer), response

    def upload_file(self, file: PlatformFile, target_chat_ref: str, caption: str = "") -> dict:
        """Send a document to a chat.

        Args:
            file: The file to send.
            target_chat_ref: Target chat id.
            caption: Optional caption.

        Returns:
            The API ``result`` payload.
        """
        return self.send_document(target_chat_ref, file.content, caption, file.filename)

    def send_document(
        self,
        chat_id: str,
        file_path: str,
        caption: str = "",
        filename: str = "document",
    ) -> dict:
        """Upload and send a document.

        Args:
            chat_id: Target chat id.
            file_path: Raw bytes of the document.
            caption: Optional caption.
            filename: Name shown to the user.

        Returns:
            The API ``result`` payload.
        """
        response = requests.post(
            f"{self.bot_api_url}/sendDocument",
            data={"chat_id": chat_id, "caption": caption},
            files={"document": (filename, file_path, "application/octet-stream")},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        self._validate_json_response(body)
        return body.get("result", {})

    def send_photo(self, chat_id: str, file_path: str, caption: str = "") -> dict:
        """Upload and send a photo (used for payment receipts).

        Args:
            chat_id: Target chat id.
            file_path: Raw image bytes.
            caption: Optional caption.

        Returns:
            The API ``result`` payload.
        """
        response = requests.post(
            f"{self.bot_api_url}/sendPhoto",
            data={"chat_id": chat_id, "caption": caption},
            files={"photo": ("receipt.jpg", file_path, "image/jpeg")},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        self._validate_json_response(body)
        return body.get("result", {})

    # --- messages ----------------------------------------------------------

    def send_message(self, chat_id: str, text: str) -> dict:
        """Send a text message.

        Args:
            chat_id: Target chat id.
            text: Message text.

        Returns:
            The API ``result`` payload (contains ``message_id``).
        """
        return self._post("sendMessage", {"chat_id": chat_id, "text": text})

    def send_message_with_id(self, chat_id: str, text: str) -> str:
        """Send a message and return its id (used by the progress bar).

        Args:
            chat_id: Target chat id.
            text: Message text.

        Returns:
            The message id as a string.
        """
        return str(self.send_message(chat_id, text).get("message_id", ""))

    def _send_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Send a message carrying a keyboard markup.

        ``markup`` is sent as a nested object, not ``json.dumps(markup)``: the
        body is posted as JSON, so the whole payload — including the keyboard —
        is encoded in one go. Wrapping the keyboard in a string would make
        Telegram answer *Bad Request: can't parse reply_markup*.

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: Serialised keyboard.

        Returns:
            The API ``result`` payload.
        """
        return self._post(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "reply_markup": _style_keyboard_markup(markup)},
        )

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Send a message with a ready-made keyboard.

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: Serialised keyboard.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, markup)

    def send_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Alias of :meth:`send_message_with_markup`.

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: Serialised keyboard.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, markup)

    def send_message_with_keyboard(
        self,
        chat_id: str,
        text: str,
        keyboard: list[list[str]],
        selective: bool = False,
        placeholder: str = "",
    ) -> dict:
        """Send a message with a hard (reply) keyboard.

        ``is_persistent`` is essential: without it Telegram hides the custom
        keyboard as soon as the user sends any message, which looks like the
        keyboard never appeared at all.

        Args:
            chat_id: Target chat id.
            text: Message text.
            keyboard: Rows of button labels (Persian is fine).
            selective: Show the keyboard only to this user (useful in groups).
            placeholder: Optional placeholder for the text input field.

        Returns:
            The API ``result`` payload.
        """
        markup: dict = {
            "keyboard": [[{"text": str(label)} for label in row] for row in keyboard],
            "resize_keyboard": True,
            "one_time_keyboard": False,
            "is_persistent": True,
        }
        if selective:
            markup["selective"] = True
        if placeholder:
            markup["input_field_placeholder"] = placeholder
        return self._send_with_markup(chat_id, text, markup)

    def remove_keyboard(self, chat_id: str) -> dict:
        """Hide the custom reply keyboard for this chat.

        Args:
            chat_id: Target chat id.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, "منوی دکمه‌ها بسته شد.", {"remove_keyboard": True})

    def send_inline_keyboard(
        self,
        chat_id: str,
        text: str,
        buttons: list[tuple[str, str]] | list[list[tuple[str, str]]],
    ) -> dict:
        """Send a message with inline ("glass") buttons.

        Args:
            chat_id: Target chat id.
            text: Message text.
            buttons: Flat ``(label, callback_data)`` pairs or a list of rows.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, build_inline_markup(buttons))

    def send_webapp_button(self, chat_id: str, text: str, label: str, webapp_url: str) -> dict:
        """Send a message with a Telegram Mini App (WebApp) button.

        Args:
            chat_id: Target chat id.
            text: Message text.
            label: Button label.
            webapp_url: HTTPS URL of the mini app.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(
            chat_id,
            text,
            {"inline_keyboard": [[{"text": str(label), "web_app": {"url": webapp_url}}]]},
        )

    # --- editing -----------------------------------------------------------

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        """Edit a message in place (progress bar, submenu navigation).

        Args:
            chat_id: Chat the message lives in.
            message_id: Id of the message to edit.
            text: New text.
            markup: Optional new keyboard; ``None`` keeps the current one.

        Returns:
            The API ``result`` payload.
        """
        body: dict = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if markup is not None:
            body["reply_markup"] = _style_keyboard_markup(markup)
        return self._post("editMessageText", body)

    def edit_message_reply_markup(self, chat_id: str, message_id: int, markup: dict) -> dict:
        """Replace only the keyboard of an existing message.

        Args:
            chat_id: Chat the message lives in.
            message_id: Id of the message.
            markup: The new keyboard.

        Returns:
            The API ``result`` payload.
        """
        return self._post(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": _style_keyboard_markup(markup),
            },
        )

    def delete_message(self, chat_id: str, message_id: int) -> dict:
        """Delete a message outright.

        Used when a status message has been replaced by real content (the
        progress message once a file result arrives): leaving it behind would
        put an orphan line above the file.

        Args:
            chat_id: Chat the message lives in.
            message_id: Id of the message to delete.

        Returns:
            The API ``result`` payload.
        """
        return self._post("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> dict:
        """Acknowledge an inline button press.

        Args:
            callback_query_id: Id from the callback update.
            text: Optional toast text.
            show_alert: Show a modal alert instead of a toast.

        Returns:
            The API ``result`` payload.
        """
        body: dict = {"callback_query_id": callback_query_id, "text": text}
        if show_alert:
            body["show_alert"] = True
        return self._post("answerCallbackQuery", body)

    def get_chat_member(self, chat_id: str, user_id: str) -> dict:
        """Look up a member's status in a chat or channel.

        Backs the mandatory-join gate: the answer comes from Telegram, so the
        client cannot claim to be a member when it is not.

        Args:
            chat_id: Chat/channel id or ``@username``.
            user_id: Member to look up.

        Returns:
            The ``ChatMember`` payload — ``{"status": "member", "user": …}``.

        Raises:
            PlatformConnectorError: When Telegram rejects the call (for
                example the bot is not in that chat).
        """
        return self._post("getChatMember", {"chat_id": chat_id, "user_id": user_id})

    def set_chat_menu_button(
        self, webapp_url: str, text: str = "\U0001f680 Mini App", chat_id: str | None = None
    ) -> dict:
        """Put a Mini App button in the chat's menu bar.

        Args:
            webapp_url: HTTPS URL of the Mini App.
            text: Label shown on the button.
            chat_id: Target chat; ``None`` sets the default menu for all chats.

        Returns:
            The API ``result`` payload.
        """
        body: dict = {
            "menu_button": {
                "type": "web_app",
                "text": text,
                "web_app": {"url": webapp_url},
            }
        }
        if chat_id:
            body["chat_id"] = chat_id
        return self._post("setChatMenuButton", body)

    # --- webhook & updates -------------------------------------------------

    def set_webhook(self, url: str, secret_token: str = "") -> bool:
        """Register the webhook URL.

        Args:
            url: Public HTTPS URL that receives updates.
            secret_token: Secret echoed in ``X-Telegram-Bot-Api-Secret-Token``.

        Returns:
            ``True`` when Telegram accepted the registration.
        """
        payload: dict = {"url": url}
        if secret_token:
            payload["secret_token"] = secret_token
        return bool(self._post_raw("setWebhook", payload))

    def get_webhook_info(self) -> dict:
        """Return the current webhook status.

        Returns:
            The ``getWebhookInfo`` result (url, pending count, last error).
        """
        return self._get("getWebhookInfo")

    def delete_webhook(self, drop_pending_updates: bool = False) -> bool:
        """Remove the webhook and fall back to ``getUpdates``.

        Args:
            drop_pending_updates: Discard the updates queued so far.

        Returns:
            ``True`` when Telegram accepted the request.
        """
        return bool(self._post_raw("deleteWebhook", {"drop_pending_updates": drop_pending_updates}))

    def get_updates(self, offset: int | None = None, limit: int = 10) -> list[dict]:
        """Fetch pending updates (long-polling and local testing).

        Args:
            offset: Id of the first update to return.
            limit: Maximum number of updates.

        Returns:
            The list of update dicts (empty when there is nothing pending).
        """
        params: dict = {"limit": limit}
        if offset is not None:
            params["offset"] = offset
        result = self._get("getUpdates", params)
        return result if isinstance(result, list) else []

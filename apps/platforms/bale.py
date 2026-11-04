import os
from copy import deepcopy

import requests

from .base import PlatformConnector, PlatformConnectorError, PlatformFile


def build_inline_markup(
    buttons: "list[tuple[str, str]] | list[list[tuple[str, str]]] | list[list[dict]]",
) -> dict:
    """Serialise buttons into a Bale ``InlineKeyboardMarkup``.

    Accepts a flat list of ``(label, callback_data)`` pairs (one row) or a
    list of rows (multi-row). Already-serialised button dicts are passed
    through untouched.

    Args:
        buttons: Flat pairs, rows of pairs, or rows of button dicts.

    Returns:
        The JSON body for ``reply_markup``.
    """
    if not buttons:
        return {"inline_keyboard": []}
    first = buttons[0]
    # A flat list of pairs is one row; a list of rows is used as-is.
    nested = (
        isinstance(first, (list, tuple))
        and bool(first)
        and isinstance(first[0], (list, tuple, dict))
    )
    rows: list
    rows = list(buttons) if nested else [list(buttons)]

    serialised: list[list[dict]] = []
    for row in rows:
        built: list[dict] = []
        for button in row:
            if isinstance(button, dict):
                built.append(dict(button))
            elif isinstance(button, (list, tuple)) and len(button) == 2:
                label, data = button
                entry: dict = {"text": str(label)}
                if data:
                    entry["callback_data"] = str(data)
                built.append(entry)
        if built:
            serialised.append(built)
    return {"inline_keyboard": serialised}


def _bale_compatible_markup(markup: dict) -> dict:
    """Remove Telegram-only button styles without mutating shared markup."""
    compatible = deepcopy(markup)
    for key in ("inline_keyboard", "keyboard"):
        rows = compatible.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, list):
                for button in row:
                    if isinstance(button, dict):
                        button.pop("style", None)
    return compatible


class BaleConnector(PlatformConnector):
    platform_name = "bale"

    def __init__(self, timeout_seconds: int = 30):
        self.timeout_seconds = timeout_seconds
        self.bot_token = os.getenv("BALE_BOT_TOKEN", "")
        self.api_base = os.getenv("BALE_API_BASE", "https://tapi.bale.ai/")
        if not self.bot_token:
            raise PlatformConnectorError("Missing BALE_BOT_TOKEN.")
        # Remove trailing slash for consistency
        self.api_base = self.api_base.rstrip("/")
        self.bot_api_url = f"{self.api_base}/bot{self.bot_token}"

    def download_file(self, file_ref: str) -> PlatformFile:
        """Download file from Bale."""
        # Step 1: Get file info
        response = requests.get(
            f"{self.bot_api_url}/getFile",
            params={"file_id": file_ref},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()

        # Validate response
        self._validate_json_response(payload)

        if "result" not in payload:
            raise PlatformConnectorError("Bale getFile response missing result.")

        file_path = payload["result"].get("file_path")
        if not file_path:
            raise PlatformConnectorError("Bale response missing file_path.")

        # Step 2: Download file
        file_url = f"{self.api_base}/file/bot{self.bot_token}/{file_path}"
        file_response = requests.get(file_url, timeout=self.timeout_seconds)
        file_response.raise_for_status()

        filename = self._extract_filename(file_ref, file_path=file_path)
        mime_type = self._get_mime_type_from_response(file_response)

        return PlatformFile(content=file_response.content, filename=filename, mime_type=mime_type)

    def upload_file(self, file: PlatformFile, target_chat_ref: str, caption: str = "") -> dict:
        """Upload file to Bale."""
        response = requests.post(
            f"{self.bot_api_url}/sendDocument",
            data={"chat_id": target_chat_ref, "caption": caption},
            files={"document": (file.filename, file.content, file.mime_type)},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()

        # Validate response
        self._validate_json_response(payload)

        return payload.get("result", {})

    def send_message(self, chat_id: str, text: str) -> dict:
        """Send a text message to a chat."""
        response = requests.post(
            f"{self.bot_api_url}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()

        # Validate response
        self._validate_json_response(payload)

        return payload.get("result", {})

    def send_message_with_id(self, chat_id: str, text: str) -> str:
        """Send a message and return its ``message_id`` (for progress updates).

        Args:
            chat_id: Target chat id.
            text: Message text.

        Returns:
            The sent message id as a string.
        """
        result = self.send_message(chat_id, text)
        return str(result.get("message_id", ""))

    def _send_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """POST ``sendMessage`` with a reply/inline keyboard markup.

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: Serialised keyboard markup.

        Returns:
            The API ``result`` payload.
        """
        response = requests.post(
            f"{self.bot_api_url}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "reply_markup": _bale_compatible_markup(markup),
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return payload.get("result", {})

    def send_message_with_keyboard(
        self, chat_id: str, text: str, keyboard: list[list[str]]
    ) -> dict:
        """Send a text message with a reply keyboard.

        Args:
            chat_id: Target chat id.
            text: Message text.
            keyboard: Rows of button labels (Persian text is fine).

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(
            chat_id,
            text,
            {
                "keyboard": [[str(label) for label in row] for row in keyboard],
                "resize_keyboard": True,
                "one_time_keyboard": False,
            },
        )

    def send_inline_keyboard(
        self,
        chat_id: str,
        text: str,
        buttons: list[tuple[str, str]] | list[list[tuple[str, str]]],
    ) -> dict:
        """Send a text message with an inline keyboard.

        Args:
            chat_id: Target chat id.
            text: Message text.
            buttons: Either a flat list of ``(label, callback_data)`` pairs
                (rendered as a single row) or a list of rows for multi-row
                layouts.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, build_inline_markup(buttons))

    def send_webapp_button(self, chat_id: str, text: str, label: str, webapp_url: str) -> dict:
        """Send a message with a Bale Mini App (WebApp) button.

        Bale supports ``web_app`` inside ``InlineKeyboardButton``, similar to
        Telegram. When the user taps the button, Bale opens the given URL in an
        in-app browser and can pass user data back via a custom protocol.

        Args:
            chat_id: Target chat id.
            text: Message text shown above the button.
            label: Button label (e.g. "🚀 باز کردن مینی اپ").
            webapp_url: HTTPS URL of the Mini App.

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(
            chat_id,
            text,
            {"inline_keyboard": [[{"text": label, "web_app": {"url": webapp_url}}]]},
        )

    def send_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Send a text message with a ready-made ``reply_markup``.

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: A serialised keyboard (see ``apps.bridge.keyboards``).

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, markup)

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Alias of :meth:`send_with_markup` (the name used by the nav router).

        Args:
            chat_id: Target chat id.
            text: Message text.
            markup: A serialised keyboard (see ``apps.bridge.keyboards``).

        Returns:
            The API ``result`` payload.
        """
        return self._send_with_markup(chat_id, text, markup)

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        """Edit a previously sent message in place (edit-in-place navigation).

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
            body["reply_markup"] = _bale_compatible_markup(markup)
        response = requests.post(
            f"{self.bot_api_url}/editMessageText",
            json=body,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return payload.get("result", {})

    def edit_message_reply_markup(self, chat_id: str, message_id: int, markup: dict) -> dict:
        """Replace only the keyboard of an already sent message.

        Args:
            chat_id: Chat the message lives in.
            message_id: Id of the message.
            markup: The new keyboard.

        Returns:
            The API ``result`` payload.
        """
        response = requests.post(
            f"{self.bot_api_url}/editMessageReplyMarkup",
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": _bale_compatible_markup(markup),
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return payload.get("result", {})

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> dict:
        """Acknowledge an inline button press.

        Args:
            callback_query_id: Id received with the callback update.
            text: Optional toast text shown to the user.
            show_alert: Show a modal alert instead of a toast (only sent
                when set, so Bale's default payload is unchanged).

        Returns:
            The API ``result`` payload.
        """
        body: dict = {"callback_query_id": callback_query_id, "text": text}
        if show_alert:
            body["show_alert"] = True
        response = requests.post(
            f"{self.bot_api_url}/answerCallbackQuery",
            json=body,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()

    def send_invoice(
        self,
        *,
        chat_id: str,
        title: str,
        description: str,
        payload: str,
        provider_token: str,
        prices: list[dict],
        photo_url: str = "",
    ) -> dict:
        """Send a Bale-wallet money request (invoice).

        Args:
            chat_id: Target chat id.
            title: Product name (1–32 chars).
            description: Product description (1–255 chars).
            payload: Bot-defined payload echoed back on success (≤128 bytes).
            provider_token: Bale wallet provider token obtained from @botfather.
            prices: List of ``{"label": str, "amount": int}`` (amounts in IRR).
            photo_url: Optional product image URL.

        Returns:
            The API ``result`` payload.
        """
        body: dict = {
            "chat_id": chat_id,
            "title": title,
            "description": description,
            "payload": payload,
            "provider_token": provider_token,
            "prices": prices,
        }
        if photo_url:
            body["photo_url"] = photo_url
        response = requests.post(
            f"{self.bot_api_url}/sendInvoice",
            json=body,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body_json = response.json()
        self._validate_json_response(body_json)
        return body_json.get("result", {})

    def answer_pre_checkout_query(
        self,
        *,
        pre_checkout_query_id: str,
        ok: bool,
        error_message: str = "",
    ) -> bool:
        """Approve or reject a payment before it is finalised (must answer < 10s).

        Args:
            pre_checkout_query_id: Id from the ``pre_checkout_query`` update.
            ok: ``True`` to approve, ``False`` to reject.
            error_message: User-facing reason (required when rejecting).

        Returns:
            ``True`` when the API accepted the answer.
        """
        body: dict = {"pre_checkout_query_id": pre_checkout_query_id, "ok": ok}
        if not ok:
            body["error_message"] = error_message or "پرداخت تأیید نشد."
        response = requests.post(
            f"{self.bot_api_url}/answerPreCheckoutQuery",
            json=body,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return bool(payload.get("result", False))

    def inquire_transaction(self, transaction_id: str) -> dict:
        """Query the status of a wallet transaction.

        Args:
            transaction_id: The unique transaction id.

        Returns:
            The transaction payload (id, status, amount, userID, createdAt).
        """
        response = requests.get(
            f"{self.bot_api_url}/inquireTransaction",
            params={"transaction_id": transaction_id},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return payload.get("result", {})

    def set_webhook(self, url: str, secret_token: str = "") -> bool:
        """Register the bot webhook URL.

        Args:
            url: Public HTTPS URL that receives updates.
            secret_token: Optional shared secret echoed in ``X-Webhook-Secret``.

        Returns:
            ``True`` when the API accepted the registration.
        """
        response = requests.post(
            f"{self.bot_api_url}/setWebhook",
            json={"url": url, "secret_token": secret_token},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        return bool(payload.get("result", True))

    def get_updates(self, offset: int = 0, limit: int = 10) -> list[dict]:
        """Fetch pending updates (used by the local webhook simulator).

        Args:
            offset: Offset of the first update id to return.
            limit: Maximum number of updates.

        Returns:
            The list of update dicts (empty when there is nothing pending).
        """
        response = requests.get(
            f"{self.bot_api_url}/getUpdates",
            params={"offset": offset, "limit": limit},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        self._validate_json_response(payload)
        result = payload.get("result", [])
        return result if isinstance(result, list) else []
        payload = response.json()
        self._validate_json_response(payload)
        return payload.get("result", {})

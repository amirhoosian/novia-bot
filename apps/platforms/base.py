from dataclasses import dataclass

import requests


class PlatformConnectorError(Exception):
    pass


@dataclass
class PlatformFile:
    content: bytes
    filename: str
    mime_type: str


class PlatformConnector:
    """Base class for platform connectors."""

    platform_name: str = ""
    timeout_seconds: int = 30

    def download_file(self, file_ref: str) -> PlatformFile:
        """Download a file from the platform."""
        raise NotImplementedError

    def upload_file(self, file: PlatformFile, target_chat_ref: str, caption: str = "") -> dict:
        """Upload a file to the platform."""
        raise NotImplementedError

    def send_message(self, chat_id: str, text: str) -> dict:
        """Send a plain text message."""
        raise NotImplementedError

    def get_chat_member(self, chat_id: str, user_id: str) -> dict | None:
        """Return the membership record of ``user_id`` inside ``chat_id``.

        Platforms without a membership API keep the base implementation, which
        answers ``None``. Callers (the mandatory-join gate) treat ``None`` as
        *cannot verify* and let the user through — a missing API must never
        lock a whole platform out of the bot.

        Args:
            chat_id: Chat/channel id or ``@username``.
            user_id: Member to look up.

        Returns:
            The raw membership payload (``{"status": "member", …}``) or
            ``None`` when the platform cannot answer.
        """
        return None

    def answer_callback_query(
        self, callback_query_id: str, text: str = "", show_alert: bool = False
    ) -> dict:
        """Acknowledge an inline-button press so the client stops its spinner.

        Args:
            callback_query_id: Press to acknowledge.
            text: Optional toast text.
            show_alert: Show a modal alert instead of a toast (denials,
                already-settled presses).
        """
        raise NotImplementedError

    def delete_message(self, chat_id: str, message_id: int) -> dict:
        """Delete a message (used to retire a status message)."""
        raise NotImplementedError

    def send_message_with_markup(self, chat_id: str, text: str, markup: dict) -> dict:
        """Send a message with an inline keyboard.

        Every live platform (Bale, Telegram) implements this; the declaration
        lives here so the rest of the code can type-check against one contract.

        Args:
            chat_id: Target chat id.
            text: Message body.
            markup: The inline keyboard payload.

        Returns:
            The API ``result`` payload.
        """
        raise NotImplementedError

    def edit_message_text(
        self, chat_id: str, message_id: int, text: str, markup: dict | None = None
    ) -> dict:
        """Edit a message in place, optionally replacing its keyboard.

        Args:
            chat_id: Chat the message lives in.
            message_id: Id of the message to rewrite.
            text: New message body.
            markup: New keyboard, or ``None`` to keep the current one.

        Returns:
            The API ``result`` payload.
        """
        raise NotImplementedError

    def send_webapp_button(self, chat_id: str, text: str, label: str, webapp_url: str) -> dict:
        """Send a message carrying a Mini App button.

        Args:
            chat_id: Target chat id.
            text: Message body.
            label: Button label.
            webapp_url: HTTPS URL of the Mini App.

        Returns:
            The API ``result`` payload.
        """
        raise NotImplementedError

    # Common HTTP helper methods

    def _validate_json_response(self, response_json: dict, expected_ok_key: str = "ok") -> dict:
        """
        Validate API response format.

        Args:
            response_json: Response JSON dictionary
            expected_ok_key: Key to check for success status (usually "ok")

        Returns:
            Validated response JSON

        Raises:
            PlatformConnectorError: If response indicates error
        """
        if not response_json.get(expected_ok_key):
            error_msg = response_json.get("description") or response_json.get(
                "error", "Unknown error"
            )
            raise PlatformConnectorError(f"{self.platform_name} API error: {error_msg}")

        return response_json

    def _extract_filename(
        self, file_ref: str, file_path: str | None = None, url: str | None = None
    ) -> str:
        """
        Extract filename from path, URL, or use file_ref as fallback.

        Args:
            file_ref: File reference/ID
            file_path: File path from API response
            url: URL to extract filename from

        Returns:
            Extracted filename
        """
        if file_path:
            filename = file_path.split("/")[-1]
            if filename:
                return filename

        if url:
            filename = url.split("/")[-1]
            if filename:
                return filename

        return f"{file_ref}.bin"

    def _get_mime_type_from_response(self, response: requests.Response) -> str:
        """Extract MIME type from response headers."""
        return response.headers.get("content-type", "application/octet-stream")

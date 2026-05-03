import os
import requests

from .base import PlatformConnector, PlatformConnectorError, PlatformFile


class TelegramConnector(PlatformConnector):
    platform_name = "telegram"

    def __init__(self, timeout_seconds: int = 30):
        self.timeout_seconds = timeout_seconds
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.api_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org")
        if not self.bot_token:
            raise PlatformConnectorError("Missing TELEGRAM_BOT_TOKEN.")
        self.bot_api_url = f"{self.api_base}/bot{self.bot_token}"
        self.file_api_url = f"{self.api_base}/file/bot{self.bot_token}"

    def download_file(self, file_ref: str) -> PlatformFile:
        """Download file from Telegram."""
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
            raise PlatformConnectorError("Telegram getFile response missing result.")
        
        file_path = payload["result"]["file_path"]
        filename = self._extract_filename(file_ref, file_path=file_path)
        
        # Download actual file
        file_response = requests.get(
            f"{self.file_api_url}/{file_path}",
            timeout=self.timeout_seconds
        )
        file_response.raise_for_status()
        mime_type = self._get_mime_type_from_response(file_response)
        
        return PlatformFile(
            content=file_response.content,
            filename=filename,
            mime_type=mime_type
        )

    def upload_file(self, file: PlatformFile, target_chat_ref: str, caption: str = "") -> dict:
        """Upload file to Telegram."""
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

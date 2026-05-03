import os
import requests

from .base import PlatformConnector, PlatformConnectorError, PlatformFile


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
        
        return PlatformFile(
            content=file_response.content,
            filename=filename,
            mime_type=mime_type
        )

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
        
        return payload.get("result", {})

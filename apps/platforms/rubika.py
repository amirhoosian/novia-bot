import os
import requests

from .base import PlatformConnector, PlatformConnectorError, PlatformFile


class RubikaConnector(PlatformConnector):
    platform_name = "rubika"

    def __init__(self, timeout_seconds: int = 30):
        self.timeout_seconds = timeout_seconds
        self.bot_token = os.getenv("RUBIKA_BOT_TOKEN", "")
        self.api_base = os.getenv("RUBIKA_API_BASE", "https://botapi.rubika.ir/v3/")
        if not self.bot_token:
            raise PlatformConnectorError("Missing RUBIKA_BOT_TOKEN.")
        # Remove trailing slash for consistency
        self.api_base = self.api_base.rstrip("/")

    def _call_api(self, method: str, data: dict = None) -> dict:
        """Helper method to call Rubika API."""
        url = f"{self.api_base}/{self.bot_token}/{method}"
        response = requests.post(
            url,
            json=data or {},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def download_file(self, file_ref: str) -> PlatformFile:
        """Download file from Rubika."""
        # Step 1: Get download URL
        payload = self._call_api("getFile", {"file_id": file_ref})
        
        if "download_url" not in payload:
            error_msg = payload.get("description", "Rubika getFile failed")
            raise PlatformConnectorError(f"Rubika error: {error_msg}")
        
        download_url = payload["download_url"]
        
        # Step 2: Download file
        file_response = requests.get(download_url, timeout=self.timeout_seconds)
        file_response.raise_for_status()
        
        filename = self._extract_filename(file_ref, url=download_url)
        mime_type = self._get_mime_type_from_response(file_response)
        
        return PlatformFile(
            content=file_response.content,
            filename=filename,
            mime_type=mime_type
        )

    def upload_file(self, file: PlatformFile, target_chat_ref: str, caption: str = "") -> dict:
        """Upload file to Rubika."""
        # Step 1: Request upload URL
        file_type = self._get_file_type(file.mime_type)
        upload_response = self._call_api("requestSendFile", {"type": file_type})
        
        if "upload_url" not in upload_response:
            error_msg = upload_response.get("description", "Rubika requestSendFile failed")
            raise PlatformConnectorError(f"Rubika upload error: {error_msg}")
        
        upload_url = upload_response["upload_url"]
        
        # Step 2: Upload file
        file_upload_response = requests.post(
            upload_url,
            files={"file": (file.filename, file.content, file.mime_type)},
            timeout=self.timeout_seconds,
        )
        file_upload_response.raise_for_status()
        upload_result = file_upload_response.json()
        
        if "file_id" not in upload_result:
            raise PlatformConnectorError("Rubika file upload missing file_id")
        
        file_id = upload_result["file_id"]
        
        # Step 3: Send file
        send_data = {
            "chat_id": target_chat_ref,
            "file_id": file_id,
        }
        if caption:
            send_data["text"] = caption
        
        result = self._call_api("sendFile", send_data)
        
        if "message_id" not in result:
            error_msg = result.get("description", "Rubika sendFile failed")
            raise PlatformConnectorError(f"Rubika sendFile error: {error_msg}")
        
        return result

    @staticmethod
    def _get_file_type(mime_type: str) -> str:
        """Map MIME type to Rubika FileTypeEnum."""
        if "gif" in mime_type:
            return "Gif"
        elif mime_type.startswith("image/"):
            return "Image"
        elif mime_type.startswith("video/"):
            return "Video"
        elif mime_type.startswith("audio/"):
            if "ogg" in mime_type or "wav" in mime_type:
                return "Voice"
            return "Music"
        else:
            return "File"


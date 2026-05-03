from dataclasses import dataclass
import requests
from typing import Optional, Dict, Any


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
            error_msg = response_json.get("description") or response_json.get("error", "Unknown error")
            raise PlatformConnectorError(f"{self.platform_name} API error: {error_msg}")
        
        return response_json
    
    def _extract_filename(self, file_ref: str, file_path: Optional[str] = None, url: Optional[str] = None) -> str:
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

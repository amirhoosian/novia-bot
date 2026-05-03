from apps.platforms.base import PlatformConnectorError
from apps.platforms.registry import get_connector


class BridgeServiceError(Exception):
    pass


class FileRelayService:
    def relay_between_platforms(
        self,
        *,
        source_platform: str,
        target_platform: str,
        source_file_ref: str,
        target_chat_ref: str,
        caption: str = "",
    ) -> dict:
        try:
            source_connector = get_connector(source_platform)
            target_connector = get_connector(target_platform)
        except PlatformConnectorError as exc:
            raise BridgeServiceError(str(exc)) from exc

        downloaded_file = source_connector.download_file(source_file_ref)
        upload_result = target_connector.upload_file(
            file=downloaded_file,
            target_chat_ref=target_chat_ref,
            caption=caption,
        )
        return {
            "status": "success",
            "filename": downloaded_file.filename,
            "upload_result": upload_result,
        }

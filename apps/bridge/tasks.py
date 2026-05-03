from celery import shared_task

from .models import BridgeTransfer
from .services import BridgeServiceError, FileRelayService


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    retry_kwargs={"max_retries": 5},
)
def process_bridge_transfer(self, transfer_id: int) -> dict:
    transfer = BridgeTransfer.objects.get(id=transfer_id)
    if transfer.status != "pending":
        return {"status": transfer.status, "transfer_id": transfer.id}

    relay_service = FileRelayService()
    try:
        result = relay_service.relay_between_platforms(
            source_platform=transfer.source_platform,
            target_platform=transfer.target_platform,
            source_file_ref=transfer.source_file_ref,
            target_chat_ref=transfer.target_chat_ref,
            caption=transfer.caption,
        )
    except BridgeServiceError as exc:
        transfer.mark_failed(str(exc))
        raise
    except Exception as exc:
        transfer.mark_failed(f"Unexpected error: {str(exc)}")
        raise

    transfer.mark_success(result.get("upload_result", {}))
    return {"status": "success", "transfer_id": transfer.id}

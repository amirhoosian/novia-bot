"""Utility functions for bridge operations."""
from typing import Optional, Any
from .models import BridgeTransfer, TransferStatus


def check_duplicate_transfer(
    user: Any, idempotency_key: Optional[str]
) -> Optional[BridgeTransfer]:
    """
    Check if a transfer with the same idempotency key already exists for this user.
    
    Returns:
        BridgeTransfer instance if found, None otherwise
    """
    if not idempotency_key:
        return None
    
    return BridgeTransfer.objects.filter(
        user=user,
        idempotency_key=idempotency_key,
    ).first()


def format_transfer_response(transfer: BridgeTransfer, **kwargs) -> dict:
    """
    Format a transfer response with standard structure.
    
    Args:
        transfer: BridgeTransfer instance
        **kwargs: Additional fields to include (e.g., duplicate=True, queued=True)
    
    Returns:
        Dictionary with transfer data and metadata
    """
    from .serializers import BridgeTransferSerializer
    
    payload = BridgeTransferSerializer(transfer).data
    payload.update(kwargs)
    return payload


def is_transfer_complete(transfer: BridgeTransfer) -> bool:
    """Check if a transfer is in a final state."""
    return transfer.status in [TransferStatus.SUCCESS, TransferStatus.FAILED]

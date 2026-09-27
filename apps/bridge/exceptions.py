"""Custom exceptions for the bridge module."""


class BridgeException(Exception):
    """Base exception for bridge operations."""

    pass


class BridgeServiceError(BridgeException):
    """Error during bridge service operations."""

    pass


class PlatformError(BridgeException):
    """Error from platform connector."""

    pass


class DuplicateTransferError(BridgeException):
    """Duplicate transfer request detected."""

    pass


class NoLinkedIdentityError(BridgeException):
    """User has no linked identity on the platform."""

    pass


class InvalidTransferStatusError(BridgeException):
    """Invalid transfer status for the requested operation."""

    pass


class InvalidPlatformError(BridgeException):
    """Unsupported or invalid platform."""

    pass

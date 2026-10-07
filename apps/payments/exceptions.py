"""Payment-domain exceptions."""


class PurchasePaymentError(Exception):
    """Raised when a payment transition is not allowed in the current state."""

    pass

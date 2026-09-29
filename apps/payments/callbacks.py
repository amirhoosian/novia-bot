"""Registers the card-payment decision buttons with the callback router."""

from __future__ import annotations

from apps.bridge.callbacks import register_callback

from . import card
from .commands import handle_decision_callback

register_callback(card.APPROVE_PREFIX, handle_decision_callback)
register_callback(card.REJECT_PREFIX, handle_decision_callback)

__all__ = ["handle_decision_callback"]

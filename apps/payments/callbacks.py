"""Registers the payment decision buttons with the callback router.

Two families live side by side:

* ``pay:ok:`` / ``pay:no:`` — a card-to-card payment for a **plan**;
* ``top:ok:`` / ``top:no:`` — a card-to-card **wallet top-up**.

Importing this module registers both (idempotent), which is why
:mod:`apps.bridge.views` imports it on every callback query.
"""

from __future__ import annotations

from apps.bridge.callbacks import register_callback

from . import card, topup
from .commands import handle_decision_callback, handle_topup_decision

register_callback(card.APPROVE_PREFIX, handle_decision_callback)
register_callback(card.REJECT_PREFIX, handle_decision_callback)
register_callback(topup.APPROVE_PREFIX, handle_topup_decision)
register_callback(topup.REJECT_PREFIX, handle_topup_decision)

__all__ = ["handle_decision_callback", "handle_topup_decision"]

"""Live progress reporting for slow file operations.

File tools can take 3–15 seconds. Instead of leaving the user staring at one
static "⏳ processing…" line, the status message is **edited in place** at each
stage (download → process → send). Everything degrades silently: if the client
cannot edit, we simply stop updating rather than spam the chat.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: Spinner frames for the animated progress line.
FRAMES = ("⏳", "⏱️", "🔄")


@dataclass
class Progress:
    """A single message that is edited as the work advances.

    Attributes:
        platform: Platform name.
        chat_id: Target chat.
        title: Short name of the action, e.g. ``/extract``.
        _message_id: Id of the status message once it has been sent.
        _stops: Whether the reporter is still allowed to edit.
    """

    platform: str
    chat_id: str
    title: str
    _message_id: str = ""
    _stops: bool = field(default=True, repr=False)

    def _connector(self):
        """Return the platform connector.

        Returns:
            The connector, or ``None`` when it cannot be built.
        """
        from apps.platforms.registry import get_connector

        try:
            return get_connector(self.platform)
        except Exception:  # pragma: no cover - platform misconfigured
            logger.debug("No connector for %s", self.platform)
            return None

    def start(self, note: str = "در حال دریافت فایل") -> None:
        """Send the initial status message.

        Args:
            note: What is happening right now.
        """
        connector = self._connector()
        if connector is None:
            self._stops = False
            return
        try:
            self._message_id = connector.send_message_with_id(
                self.chat_id, f"{FRAMES[0]} <b>{self.title}</b>\n{note}…"
            )
        except Exception:
            logger.debug("Could not send progress message", exc_info=True)
            self._stops = False

    def update(self, note: str, frame: int = 1) -> bool:
        """Edit the status message to show a new stage.

        Args:
            note: What is happening right now.
            frame: Spinner frame index.

        Returns:
            ``True`` when the edit was delivered, ``False`` otherwise.
        """
        if not self._stops or not self._message_id.isdigit():
            return False
        connector = self._connector()
        if connector is None:
            return False
        try:
            connector.edit_message_text(
                self.chat_id,
                int(self._message_id),
                f"{FRAMES[frame % len(FRAMES)]} <b>{self.title}</b>\n{note}…",
            )
            return True
        except Exception:
            # Editing is best-effort: stop trying, keep the chat clean.
            logger.debug("Could not edit progress message", exc_info=True)
            self._stops = False
            return False

    def done(self, note: str) -> None:
        """Finish the status message with a final line.

        Args:
            note: Final status text.
        """
        self.update(f"✅ {note}", frame=0)

    def fail(self, note: str) -> None:
        """Report an error, never losing it.

        The status message is edited when possible; if the client cannot edit
        (or the message id is unknown) a normal message is sent instead, so a
        failure is never silent.

        Args:
            note: Error text.
        """
        if self.update(f"❌ {note}", frame=0):
            return
        connector = self._connector()
        if connector is None:
            return
        try:
            connector.send_message(self.chat_id, f"❌ {note}")
        except Exception:  # pragma: no cover - network is already failing
            logger.exception("Could not deliver the error message")

    def abandon(self) -> None:
        """Stop updating without changing the last line."""
        self._stops = False


#: Persian stage names, so the status line reads naturally.
STAGES: dict[str, str] = {
    "download": "در حال دریافت فایل",
    "process": "در حال پردازش",
    "upload": "در حال ارسال نتیجه",
    "cached": "از حافظه موقت خوانده شد",
}

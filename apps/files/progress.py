"""Live progress reporting for slow file operations.

File tools can take 3–15 seconds. Instead of leaving the user staring at one
static "⏳ processing…" line, **one** status message is sent and then edited in
place through the four stages of the pipeline:

1. 📥 file received + ⬇️ downloading (20 %)
2. ⚙️ processing with the tool name (50 %)
3. ⬆️ uploading the result (80 %)
4. ✅ done, with the elapsed time (100 %)

Everything degrades silently: if the client cannot edit, we simply stop
updating rather than spam the chat, and a failure is still delivered as a
normal message so it is never lost.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .services import human_size

logger = logging.getLogger(__name__)

#: Spinner frames for the status line (frame 0 doubles as the "done" marker).
FRAMES = ("⏳", "⏱️", "🔄")

#: Percent shown at each stage of the pipeline.
STAGE_PERCENT: dict[str, int] = {
    "download": 20,
    "process": 50,
    "upload": 80,
    "done": 100,
}

#: Persian stage names, so the status line reads naturally.
STAGES: dict[str, str] = {
    "download": "در حال دریافت فایل از تلگرام",
    "process": "در حال پردازش",
    "upload": "در حال آپلود نتیجه",
    "cached": "از حافظه موقت خوانده شد",
}

#: Digits and the decimal mark used by the Persian UI.
_FA_TRANSLATION = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")


def to_persian_digits(value: object) -> str:
    """Render a number with Persian digits (``12.5`` → ``۱۲٫۵``).

    Args:
        value: Any number; it is stringified first.

    Returns:
        The value written with Persian digits.
    """
    return str(value).translate(_FA_TRANSLATION)


def progress_bar(percent: int, width: int = 10) -> str:
    """Render a ``▓``/``░`` bar with a Persian percentage label.

    Args:
        percent: Completion in the range 0–100.
        width: Number of cells in the bar.

    Returns:
        e.g. ``▓▓▓▓▓░░░░░ ۵۰٪``.
    """
    filled = max(0, min(width, int(width * percent / 100)))
    return f"{'▓' * filled}{'░' * (width - filled)} {to_persian_digits(int(percent))}٪"


def _with_dots(text: str) -> str:
    """Append an ellipsis once, so notes read as an ongoing action."""
    return text if text.endswith((".", "...", "…")) else f"{text}..."


@dataclass
class Progress:
    """A single message that is edited as the work advances.

    Attributes:
        platform: Platform name.
        chat_id: Target chat.
        title: Short name of the action, e.g. ``/extract``.
        _message_id: Id of the status message once it has been sent.
        _stops: Whether the reporter is still allowed to edit.
        _started_at: Monotonic timestamp used for the elapsed-time line.
    """

    platform: str
    chat_id: str
    title: str
    _message_id: str = ""
    _stops: bool = field(default=True, repr=False)
    _started_at: float = field(default=0.0, repr=False)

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

    # --- rendering --------------------------------------------------------

    @staticmethod
    def _body(note: str, percent: int | None, bar: bool = True) -> str:
        """Build the stage body: the note plus its progress bar.

        Args:
            note: Persian line(s) describing the stage.
            percent: Bar position, or ``None`` for no bar.
            bar: Whether to render the bar at all.

        Returns:
            The body text.
        """
        lines = [note]
        if bar and percent is not None:
            lines.append(progress_bar(percent))
        return "\n".join(lines)

    def _send(self, note: str, percent: int | None = None, frame: int = 0) -> None:
        """Send the initial status message."""
        connector = self._connector()
        if connector is None:
            self._stops = False
            return
        text = f"{FRAMES[frame % len(FRAMES)]} <b>{self.title}</b>\n{self._body(note, percent)}"
        try:
            self._message_id = connector.send_message_with_id(self.chat_id, text)
        except Exception:
            logger.debug("Could not send progress message", exc_info=True)
            self._stops = False

    # --- stages -----------------------------------------------------------

    def start(
        self,
        note: str = STAGES["download"],
        filename: str = "",
        size: int = 0,
        icon: str = "⬇️",
    ) -> None:
        """Stage 1 (20 %): the upload arrived, the download is running.

        Args:
            note: What is happening right now (defaults to the download line).
            filename: Name reported by the platform, shown to the user.
            size: Declared size in bytes; ``0`` hides the size.
            icon: Marker in front of the activity line.
        """
        self._started_at = time.monotonic()
        lines: list[str] = []
        if filename:
            shown = f" ({human_size(size)})" if size else ""
            lines.append(f"📥 فایل دریافت شد: {filename}{shown}")
        lines.append(f"{icon} {_with_dots(note)}")
        self._send("\n".join(lines), STAGE_PERCENT["download"], frame=0)

    def processing(self, tool: str = "") -> None:
        """Stage 2 (50 %): the file is being processed.

        Args:
            tool: Action id shown to the user, e.g. ``extract``.
        """
        note = f"{STAGES['process']} ({tool})" if tool else STAGES["process"]
        self.update(f"⚙️ {_with_dots(note)}", frame=1, percent=STAGE_PERCENT["process"])

    def uploading(self) -> None:
        """Stage 3 (80 %): the result is on its way back."""
        self.update(f"⬆️ {_with_dots(STAGES['upload'])}", frame=2, percent=STAGE_PERCENT["upload"])

    def cached(self) -> None:
        """Stage 3 shortcut: the answer came from the local cache."""
        self.update(f"⚡ {STAGES['cached']}", frame=2, percent=STAGE_PERCENT["upload"])

    def done(self, note: str = "📄 فایل نتیجه ارسال شد", markup: dict | None = None) -> None:
        """Stage 4 (100 %): finished, with the elapsed time.

        Args:
            note: Final status text (defaults to the delivered-file line).
            markup: Optional keyboard of follow-up actions (``🔁 دوباره`` …).
        """
        elapsed = time.monotonic() - self._started_at if self._started_at else 0.0
        body = f"✅ انجام شد در {to_persian_digits(f'{elapsed:.1f}')} ثانیه\n{note}"
        self.update(body, frame=0, percent=STAGE_PERCENT["done"], dots=False, markup=markup)

    def finish(self, text: str, markup: dict | None = None) -> bool:
        """Turn the status line into the final message, verbatim.

        Unlike :meth:`update` the text is sent as-is — no title, no spinner and
        no bar — so the line can become the "file received" receipt with its
        tool picker attached instead of leaving the user a stray status message.

        Args:
            text: Exact body of the final message.
            markup: Keyboard to attach.

        Returns:
            ``True`` when the message reached the user.
        """
        if self._stops and self._message_id.isdigit():
            connector = self._connector()
            if connector is not None:
                try:
                    connector.edit_message_text(self.chat_id, int(self._message_id), text, markup)
                    return True
                except Exception:
                    logger.debug("Could not edit the status message", exc_info=True)
                    self._stops = False
        # The status message never made it out (or cannot be edited): send it.
        connector = self._connector()
        if connector is None:
            return False
        try:
            if markup is not None:
                connector.send_message_with_markup(self.chat_id, text, markup)
            else:
                connector.send_message(self.chat_id, text)
            return True
        except Exception:
            logger.debug("Could not deliver the final message", exc_info=True)
            return False

    def close(self, note: str) -> None:
        """End the status line with a neutral note (no ✅, no bar).

        Args:
            note: Text that replaces the last stage, e.g. a hint on what to do
                next when the upload arrived without a chosen tool.
        """
        self.update(note, frame=None, percent=None, dots=False)

    def update(
        self,
        note: str,
        frame: int | None = 1,
        percent: int | None = None,
        dots: bool = True,
        markup: dict | None = None,
    ) -> bool:
        """Edit the status message to show a new stage.

        Args:
            note: What is happening right now.
            frame: Spinner frame index, or ``None`` for no spinner at all.
            percent: Bar position, or ``None`` to keep the body bar-less.
            dots: Whether to mark the note as an ongoing action.
            markup: Keyboard to attach to the edit; ``None`` keeps the current
                one (or none at all).

        Returns:
            ``True`` when the edit was delivered, ``False`` otherwise.
        """
        if not self._stops or not self._message_id.isdigit():
            return False
        connector = self._connector()
        if connector is None:
            return False
        text_note = _with_dots(note) if dots else note
        spinner = "" if frame is None else f"{FRAMES[frame % len(FRAMES)]} "
        try:
            connector.edit_message_text(
                self.chat_id,
                int(self._message_id),
                f"{spinner}<b>{self.title}</b>\n{self._body(text_note, percent)}",
                markup,
            )
            return True
        except Exception:
            # Editing is best-effort: stop trying, keep the chat clean.
            logger.debug("Could not edit progress message", exc_info=True)
            self._stops = False
            return False

    def fail(self, note: str) -> None:
        """Report an error, never losing it.

        The status message is edited when possible; if the client cannot edit
        (or the message id is unknown) a normal message is sent instead, so a
        failure is never silent.

        Args:
            note: Error text.
        """
        if self.update(f"❌ {note}", frame=0, dots=False):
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


__all__ = [
    "FRAMES",
    "STAGES",
    "STAGE_PERCENT",
    "Progress",
    "progress_bar",
    "to_persian_digits",
]

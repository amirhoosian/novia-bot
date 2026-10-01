"""Real-time progress reporting for slow file operations.

File tools can take 3–15 seconds. Instead of leaving the user staring at one
static "⏳ processing…" line, **one** status message is sent and then edited in
place through the pipeline:

1. ⬇️ downloading — a live percentage streamed from the connector in 64 KB
   chunks, rendered as ``▓▓▓░░░░░░░ ۳۰٪  (۲٫۱ از ۷ مگابایت)``
2. ⚙️ processing — an animated ``[▓▓▓▓▓▓░░░░] در حال اجра…`` line rotated by a
   background thread while the tool runs on the main thread
3. ⬆️ uploading — an estimated percentage that climbs towards the cap
4. ✅ done — ``✅ انجام شد در {time} ثانیه``, with **no** bar

Two rules keep the chat quiet and readable:

* **rate limit** — intermediate edits (live %, animation frames) are skipped
  unless at least :data:`MIN_EDIT_INTERVAL` seconds passed since the previous
  edit *of that chat*; stage transitions and the final answer are never held
  back.
* **the status message is retired** — a text result turns it into the answer
  in place, a file result deletes it so the file is the last thing in the chat.

Everything degrades silently: if the client cannot edit, we simply stop
updating rather than spam the chat, and a failure is still delivered as a
normal message so it is never lost.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from config.feature_flags import FEATURE_FLAGS

from .services import human_size

logger = logging.getLogger(__name__)

#: Minimum seconds between two *intermediate* edits of the same chat (stage
#: transitions and final answers are exempt — see :meth:`Progress.update`).
MIN_EDIT_INTERVAL = 1.2

#: Seconds between two animation frames while the tool runs.
ANIMATE_SECONDS = 1.5

#: Spinner frames for the status line (frame 0 doubles as the "done" marker).
FRAMES = ("⏳", "⏱️", "🔄")

#: Animated bar of the processing stage: grows, then breathes back.
PROCESS_BARS = ("▓▓░░░░░░░░", "▓▓▓▓░░░░░░", "▓▓▓▓▓▓░░░░", "▓▓▓▓▓▓▓▓░░")

#: Percent at which each stage renders its numeric bar. The download bar then
#: climbs live; the processing stage shows only its animated bar.
STAGE_PERCENT: dict[str, int] = {
    "download": 0,
    "process": 50,
    "upload": 60,
    "done": 100,
}

#: The upload percentage is an estimate: it starts at ``upload`` and the
#: animator walks it up to ``UPLOAD_MAX_PERCENT`` (it never claims 100 %,
#: because only the final line may do that).
UPLOAD_MAX_PERCENT = 90
UPLOAD_STEP = 15

#: Persian stage names, so the status line reads naturally.
STAGES: dict[str, str] = {
    "download": "در حال دانلود از تلگرام",
    "process": "در حال پردازش",
    "upload": "در حال آپلود نتیجه",
    "cached": "از حافظه موقت خوانده شد",
}

#: Digits and the decimal mark used by the Persian UI.
_FA_TRANSLATION = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹٫")

#: ``platform, chat id`` -> monotonic time of the last edit (rate limiting).
_LAST_EDIT: dict[tuple[str, str], float] = {}

#: Keep the rate-limit table from growing without bound on a long-lived bot.
_RATE_TABLE_LIMIT = 512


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


def _size_pair(received: int, total: int) -> str:
    """Render ``(۲٫۱ از ۷ مگابایت)`` from two byte counts.

    The unit is written once when both sides share it, so the line stays short.

    Args:
        received: Bytes read so far.
        total: Total bytes announced by the server.

    Returns:
        The Persian ``(x از y unit)`` fragment.
    """
    left, right = human_size(received), human_size(total)
    left_num, _, left_unit = left.partition(" ")
    right_num, _, right_unit = right.partition(" ")
    if left_unit and left_unit == right_unit:
        return f"({left_num} از {right_num} {left_unit})"
    return f"({left} از {right})"


def _with_dots(text: str) -> str:
    """Append an ellipsis once, so notes read as an ongoing action."""
    return text if text.endswith((".", "...", "…")) else f"{text}..."


def _record_edit(key: tuple[str, str]) -> None:
    """Stamp an edit and prune the table once it grows too large.

    Args:
        key: ``(platform, chat id)`` that was just edited.
    """
    now = time.monotonic()
    _LAST_EDIT[key] = now
    if len(_LAST_EDIT) > _RATE_TABLE_LIMIT:
        for stale in [k for k, stamp in _LAST_EDIT.items() if now - stamp > 60.0]:
            _LAST_EDIT.pop(stale, None)


def reset_rate_limits() -> None:
    """Forget every edit timestamp (used between tests)."""
    _LAST_EDIT.clear()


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
        _streamed: Whether the download reported live percentages.
        _stage: Stage the animator should draw (``process``/``upload``).
        _note: Stage line the animator keeps repeating under its animation.
        _percent: Current (estimated) upload percentage.
        _frame: Index of the next processing bar.
        _stop: Event that asks the animator to exit.
        _thread: The animator thread, while it runs.
        _lock: Serialises edits coming from the main thread and the animator.
    """

    platform: str
    chat_id: str
    title: str
    _message_id: str = ""
    _stops: bool = field(default=True, repr=False)
    _started_at: float = field(default=0.0, repr=False)
    _streamed: bool = field(default=False, repr=False)
    _stage: str = field(default="", repr=False)
    _note: str = field(default="", repr=False)
    _percent: int = field(default=0, repr=False)
    _frame: int = field(default=0, repr=False)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False, init=False)
    _thread: threading.Thread | None = field(default=None, repr=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, init=False)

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

    # --- rate limiting ----------------------------------------------------

    def _too_fast(self) -> bool:
        """Whether an intermediate edit must be skipped to respect the limit.

        Returns:
            ``True`` when the last edit of this chat is newer than
            :data:`MIN_EDIT_INTERVAL` seconds.
        """
        last = _LAST_EDIT.get((self.platform, self.chat_id))
        return last is not None and (time.monotonic() - last) < MIN_EDIT_INTERVAL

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

    # --- animation --------------------------------------------------------

    def _start_animator(self) -> None:
        """Start the background thread that rotates the stage line."""
        if not FEATURE_FLAGS["REALTIME_PROGRESS"]:
            return
        if not self._stops or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop.clear()
        thread = threading.Thread(
            target=self._animate,
            name=f"progress-{self.platform}-{self.chat_id}",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def _stop_animation(self) -> None:
        """Ask the animator to exit (idempotent)."""
        self._stage = ""
        self._stop.set()

    def _next_bar(self) -> str:
        """Return the next processing bar and advance the frame counter."""
        bar = PROCESS_BARS[self._frame % len(PROCESS_BARS)]
        self._frame += 1
        return bar

    def _animate(self) -> None:
        """Animator loop: redraw the current stage every :data:`ANIMATE_SECONDS`.

        Reads the module constants on every pass so a test can shorten the
        interval, and stops as soon as the work is finished (``_stop``) or the
        client stopped accepting edits.
        """
        while not self._stop.wait(ANIMATE_SECONDS):
            if not self._stops or not self._stage:
                return
            if self._stage == "process":
                self.update(
                    f"{self._note}\n[{self._next_bar()}] در حال اجرا…",
                    frame=1,
                    percent=None,
                    dots=False,
                    force=False,
                )
            elif self._stage == "upload":
                self._percent = min(UPLOAD_MAX_PERCENT, self._percent + UPLOAD_STEP)
                self.update(
                    self._note,
                    frame=2,
                    percent=self._percent,
                    dots=False,
                    force=False,
                )
            else:
                return

    # --- stages -----------------------------------------------------------

    def start(
        self,
        note: str = STAGES["download"],
        filename: str = "",
        size: int = 0,
        icon: str = "⬇️",
    ) -> None:
        """Stage 1: the upload arrived, the download is starting at 0 %.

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

    def download_progress(self, percent: int, received: int, total: int) -> bool:
        """Live download percentage, streamed from the connector.

        Intermediate by design: the update is dropped when it would edit the
        message more than once per :data:`MIN_EDIT_INTERVAL` seconds.

        Args:
            percent: Bytes read so far as a percentage (0–100).
            received: Bytes read so far.
            total: Total bytes announced by the server (``0`` if unknown).

        Returns:
            ``True`` when the edit was delivered.
        """
        if not FEATURE_FLAGS["REALTIME_PROGRESS"]:
            return False
        self._streamed = True
        note = (
            f"⬇️ {STAGES['download']}...\n"
            f"{progress_bar(percent)}  {_size_pair(received, total)}"
        )
        return self.update(note, frame=0, percent=None, dots=False, force=False)

    def download_finished(self) -> bool:
        """Close stage 1 at 100 % when no live percentages were available.

        Returns:
            ``True`` when an edit was sent, ``False`` when the stream already
            finished the bar itself or the message is gone.
        """
        if self._streamed:
            return False
        note = f"⬇️ {STAGES['download']}...\n{progress_bar(100)}"
        return self.update(note, frame=0, percent=None, dots=False, force=False)

    def processing(self, tool: str = "") -> None:
        """Stage 2: the file is being processed, animated in a side thread.

        Args:
            tool: Action id shown to the user, e.g. ``extract``.
        """
        note = f"{STAGES['process']} ({tool})" if tool else STAGES["process"]
        self._stage = "process"
        self._note = f"⚙️ {_with_dots(note)}"
        self._frame = 0
        self.update(
            f"{self._note}\n[{self._next_bar()}] در حال اجرا…",
            frame=1,
            percent=None,
            dots=False,
        )
        self._start_animator()

    def uploading(self) -> None:
        """Stage 3: the result is on its way back (estimated percentage)."""
        self._stage = "upload"
        self._note = f"⬆️ {_with_dots(STAGES['upload'])}"
        self._percent = STAGE_PERCENT["upload"]
        self.update(self._note, frame=2, percent=self._percent, dots=False)
        self._start_animator()

    def cached(self) -> None:
        """Stage 3 shortcut: the answer came from the local cache."""
        self._stage = "upload"
        self._note = f"⚡ {STAGES['cached']}"
        self.update(self._note, frame=2, percent=STAGE_PERCENT["upload"], dots=False)

    def done_line(self) -> str:
        """The final headline: ``✅ انجام شد در {time} ثانیه`` (no bar).

        Returns:
            The Persian headline with the elapsed time.
        """
        elapsed = time.monotonic() - self._started_at if self._started_at else 0.0
        return f"✅ انجام شد در {to_persian_digits(f'{elapsed:.1f}')} ثانیه"

    def done(self, note: str = "📄 فایل نتیجه ارسال شد", markup: dict | None = None) -> None:
        """Stage 4: finished — headline plus note, without a progress bar.

        Args:
            note: Final status text (defaults to the delivered-file line).
            markup: Optional keyboard of follow-up actions (``🔁 دوباره`` …).
        """
        self._stop_animation()
        self.update(f"{self.done_line()}\n{note}", frame=0, percent=None, dots=False, markup=markup)

    def delete(self) -> bool:
        """Remove the status message (its content arrives as a real message).

        Used when the result is a file: the file itself becomes the answer, so
        a lingering "✅ processing…" line would be an orphan above it.

        Returns:
            ``True`` when the message was deleted.
        """
        self._stop_animation()
        if not self._stops or not self._message_id.isdigit():
            return False
        connector = self._connector()
        if connector is None:
            return False
        try:
            connector.delete_message(self.chat_id, int(self._message_id))
        except Exception:
            logger.debug("Could not delete the progress message", exc_info=True)
            return False
        self._stops = False
        self._message_id = ""
        return True

    def finish(self, text: str, markup: dict | None = None) -> bool:
        """Turn the status line into the final message, verbatim.

        Unlike :meth:`update` the text is sent as-is — no title, no spinner and
        no bar — so the line can become the answer (or the "file received"
        receipt with its tool picker) instead of leaving a stray status message.

        Args:
            text: Exact body of the final message.
            markup: Keyboard to attach.

        Returns:
            ``True`` when the message reached the user.
        """
        self._stop_animation()
        if self._stops and self._message_id.isdigit():
            connector = self._connector()
            if connector is not None:
                try:
                    connector.edit_message_text(self.chat_id, int(self._message_id), text, markup)
                    _record_edit((self.platform, self.chat_id))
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
        self._stop_animation()
        self.update(note, frame=None, percent=None, dots=False)

    def update(
        self,
        note: str,
        frame: int | None = 1,
        percent: int | None = None,
        dots: bool = True,
        markup: dict | None = None,
        force: bool = True,
    ) -> bool:
        """Edit the status message to show a new stage.

        Args:
            note: What is happening right now.
            frame: Spinner frame index, or ``None`` for no spinner at all.
            percent: Bar position, or ``None`` to keep the body bar-less.
            dots: Whether to mark the note as an ongoing action.
            markup: Keyboard to attach to the edit; ``None`` keeps the current
                one (or none at all).
            force: Bypass the per-chat rate limit. Stage transitions and final
                answers pass ``True``; live percentages and animation frames
                pass ``False`` so a fast download cannot flood the chat.

        Returns:
            ``True`` when the edit was delivered, ``False`` otherwise.
        """
        if not force and self._too_fast():
            return False
        if not self._stops or not self._message_id.isdigit():
            return False
        connector = self._connector()
        if connector is None:
            return False
        text_note = _with_dots(note) if dots else note
        spinner = "" if frame is None else f"{FRAMES[frame % len(FRAMES)]} "
        with self._lock:
            try:
                connector.edit_message_text(
                    self.chat_id,
                    int(self._message_id),
                    f"{spinner}<b>{self.title}</b>\n{self._body(text_note, percent)}",
                    markup,
                )
            except Exception:
                # Editing is best-effort: stop trying, keep the chat clean.
                logger.debug("Could not edit progress message", exc_info=True)
                self._stops = False
                self._stop_animation()
                return False
            _record_edit((self.platform, self.chat_id))
        return True

    def fail(self, note: str) -> None:
        """Report an error, never losing it.

        The status message is edited when possible; if the client cannot edit
        (or the message id is unknown) a normal message is sent instead, so a
        failure is never silent.

        Args:
            note: Error text.
        """
        self._stop_animation()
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
        self._stop_animation()
        self._stops = False


__all__ = [
    "ANIMATE_SECONDS",
    "FRAMES",
    "MIN_EDIT_INTERVAL",
    "PROCESS_BARS",
    "STAGES",
    "STAGE_PERCENT",
    "UPLOAD_MAX_PERCENT",
    "UPLOAD_STEP",
    "Progress",
    "progress_bar",
    "reset_rate_limits",
    "to_persian_digits",
]

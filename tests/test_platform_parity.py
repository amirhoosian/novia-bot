"""Telegram must behave exactly like Bale.

Every scenario is executed twice — once per platform — and the results are
compared. A divergence fails the test, which is what "parity" has to mean.
"""

import json
import re
from unittest.mock import patch

import pytest

from config.feature_flags import FEATURE_FLAGS

pytestmark = pytest.mark.django_db

BALE = "bale"
TELEGRAM = "telegram"
PLATFORMS = [BALE, TELEGRAM]

ADMIN = {BALE: "259162804", TELEGRAM: "1008962574"}


def normalise(text: str) -> str:
    """Mask auto-increment ids so only meaningful content is compared.

    Wallet/subscription primary keys differ between two independent runs, so
    they are replaced by ``#`` before the texts are compared.
    """
    return re.sub(r"\d+", "#", text or "")


class Outbox:
    """Platform-agnostic recorder with the same surface both connectors expose."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.markups: list[dict] = []
        self.edits: list[str] = []
        self.callbacks: list[str] = []
        self.keyboards: list[list[list[str]]] = []
        self.uploads: list[str] = []
        self.keys: list[str] = []
        #: Ids of the messages the bot deleted (a retired progress line).
        self.deletes: list[str] = []

    def send_message(self, chat_id, text):
        self.messages.append(text)
        self.keys.append(chat_id)
        return {"message_id": 42}

    def send_message_with_id(self, chat_id, text):
        self.messages.append(text)
        self.keys.append(chat_id)
        return "42"

    def send_message_with_markup(self, chat_id, text, markup):
        self.messages.append(text)
        self.markups.append(markup)
        self.keys.append(chat_id)
        return {"message_id": 42}

    send_with_markup = send_message_with_markup

    def send_inline_keyboard(self, chat_id, text, buttons):
        self.messages.append(text)
        return {"message_id": 42}

    def send_message_with_keyboard(self, chat_id, text, keyboard):
        self.messages.append(text)
        self.keyboards.append(keyboard)
        return {"message_id": 42}

    def edit_message_text(self, chat_id, message_id, text, markup=None):
        self.edits.append(text)
        return {"message_id": message_id}

    def edit_message_reply_markup(self, chat_id, message_id, markup):
        return {"message_id": message_id}

    def delete_message(self, chat_id, message_id):
        self.deletes.append(str(message_id))
        return {"ok": True}

    def answer_callback_query(self, callback_query_id, text=""):
        self.callbacks.append(text)
        return {"ok": True}

    def download_file(self, file_ref):
        from apps.platforms.base import PlatformFile

        return PlatformFile(content="سلام دنیا".encode(), filename="a.txt", mime_type="text/plain")

    def upload_file(self, file, target_chat_ref, caption=""):
        self.uploads.append(file.filename)
        return {"message_id": 42}


@pytest.fixture
def box():
    """Fresh outbox.

    Both the registry *and* the connector classes are stubbed: command handlers
    build their own connector in ``__init__`` while the navigation layer asks
    the registry, so patching only one would miss half the replies.
    """
    out = Outbox()
    with patch("apps.platforms.registry.get_connector", return_value=out):
        with patch("apps.platforms.bale.BaleConnector", return_value=out):
            with patch("apps.platforms.telegram.TelegramConnector", return_value=out):
                from apps.bridge import commands as bridge_commands

                bridge_commands._COMMAND_HANDLERS.clear()
                yield out
                bridge_commands._COMMAND_HANDLERS.clear()


def run(platform: str, box: Outbox, text: str, user: str = ""):
    """POST a text command to a platform webhook and return the outbox."""
    from django.test import Client

    # A per-platform user keeps the two runs independent (no shared wallet).
    sender = user or ("1000" if platform == BALE else "2000")
    Client().post(
        f"/api/v1/bridge/webhooks/{platform}/",
        data=json.dumps(
            {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "from": {"id": int(sender)},
                    "chat": {"id": int(sender), "type": "private"},
                    "date": 1700000000,
                    "text": text,
                },
            }
        ),
        content_type="application/json",
    )
    return box


@pytest.fixture(autouse=True)
def platform_env(monkeypatch):
    """Enable both platforms: parity is meaningless if one is switched off."""
    monkeypatch.setenv("BALE_ENABLED", "true")
    monkeypatch.setenv("TELEGRAM_ENABLED", "true")
    monkeypatch.setenv("PAYMENT_MODE", "card")
    monkeypatch.setenv("BALE_ADMIN_USER_ID", ADMIN[BALE])
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN[TELEGRAM])
    monkeypatch.setenv("AI_API_KEY", "")


class TestCommandParity:
    """Every user-facing command answers identically on both platforms."""

    @pytest.mark.parametrize(
        "command",
        [
            "/start",
            "/help",
            "/about",
            "/status",
            "/wallet",
            "/history",
            "/plans",
            "/my_subscription",
            "/files",
            "/extract",
            "/wordcount یک دو سه",
            "/upper hello",
            "/dedupe a\na",
        ],
    )
    def test_same_answer_on_both_platforms(self, command, box) -> None:
        bale = run(BALE, box, command)
        bale_text = bale.messages[0] if bale.messages else ""
        box.messages.clear()
        box.markups.clear()
        tg = run(TELEGRAM, box, command)
        tg_text = tg.messages[0] if tg.messages else ""
        assert bale_text, f"no Bale reply for {command}"
        assert normalise(tg_text) == normalise(bale_text), f"{command} differs between platforms"

    @pytest.mark.parametrize("command", ["/ask سوال", "/summarize متن", "/translate en متن"])
    def test_graceful_messages_identical(self, command, box) -> None:
        """A missing AI key must degrade the same way on both platforms."""
        bale = run(BALE, box, command)
        bale_text = bale.messages[0] if bale.messages else ""
        box.messages.clear()
        tg = run(TELEGRAM, box, command)
        tg_text = tg.messages[0] if tg.messages else ""
        assert normalise(bale_text) == normalise(tg_text)
        assert "در حال راه‌اندازی" in bale_text

    @pytest.mark.parametrize("command", ["/subscribe pro"])
    def test_subscribe_answers_identically(self, command, box) -> None:
        """Card payments must behave the same on both platforms."""
        bale = run(BALE, box, command)
        bale_text = bale.messages[0] if bale.messages else ""
        box.messages.clear()
        tg = run(TELEGRAM, box, command)
        tg_text = tg.messages[0] if tg.messages else ""
        assert normalise(bale_text) == normalise(tg_text)
        assert bale_text, "no reply to /subscribe"

    def test_unknown_command_identical(self, box) -> None:
        bale = run(BALE, box, "/nope")
        box.messages.clear()
        tg = run(TELEGRAM, box, "/nope")
        assert normalise(bale.messages[0]) == normalise(tg.messages[0])

    def test_reply_targets_the_requesting_user(self, box) -> None:
        for platform in PLATFORMS:
            box.messages.clear()
            box.keys.clear()
            run(platform, box, "/start", user="777")
            assert box.keys and box.keys[0] == "777"


class TestKeyboardParity:
    """Glass buttons and hard keys behave the same on both platforms."""

    def test_inline_markups_identical(self, box) -> None:
        for command in ("/start", "/files", "/help"):
            box.markups.clear()
            box.messages.clear()
            bale = run(BALE, box, command)
            bale_markup = bale.markups[0] if bale.markups else None
            box.markups.clear()
            box.messages.clear()
            tg = run(TELEGRAM, box, command)
            tg_markup = tg.markups[0] if tg.markups else None
            assert bale_markup == tg_markup, f"{command} markup differs"

    def test_admin_reply_keyboard_identical(self, box, monkeypatch) -> None:
        """The hard admin keyboard keeps the same layout on Telegram.

        The owner's ``/admin`` now opens the inline glass-button panel; this
        test is about the *legacy* keyboard, so ``ADMIN_INLINE`` is off here.
        """
        from apps.bridge import commands as bridge_commands

        monkeypatch.setitem(FEATURE_FLAGS, "ADMIN_INLINE", False)
        box.keyboards.clear()
        box.messages.clear()
        bale = run(BALE, box, "/admin", user=ADMIN[BALE])
        bale_kb = list(bale.keyboards[0]) if bale.keyboards else None
        box.keyboards.clear()
        box.messages.clear()
        run(TELEGRAM, box, "/admin", user=ADMIN[TELEGRAM])
        tg_kb = list(box.keyboards[0]) if box.keyboards else None
        bridge_commands._COMMAND_HANDLERS.clear()
        assert bale_kb is not None, "no admin keyboard on Bale"
        assert bale_kb == tg_kb, "admin reply keyboard layout changed on Telegram"

    def test_admin_denied_for_normal_user(self, box) -> None:
        for platform in PLATFORMS:
            box.messages.clear()
            run(platform, box, "/admin", user="5555")
            assert "دسترسی" in box.messages[0]

    def test_admin_menu_label_opens_section(self, box) -> None:
        for platform, admin in ((BALE, ADMIN[BALE]), (TELEGRAM, ADMIN[TELEGRAM])):
            box.messages.clear()
            run(platform, box, "📊 آمار", user=admin)
            assert "آمار کلی" in box.messages[0], f"menu broken on {platform}"


class TestCallbackParity:
    """Inline presses are answered the same way."""

    def _press(self, platform: str, box: Outbox, data: str, user: str) -> None:
        from django.test import Client

        Client().post(
            f"/api/v1/bridge/webhooks/{platform}/",
            data=json.dumps(
                {
                    "update_id": 2,
                    "callback_query": {
                        "id": "cb1",
                        "from": {"id": int(user)},
                        "data": data,
                        "message": {
                            "chat": {"id": int(user)},
                            "message_id": 9,
                        },
                    },
                }
            ),
            content_type="application/json",
        )

    def test_navigation_press_edits_in_place(self, box) -> None:
        for platform in PLATFORMS:
            box.messages.clear()
            box.edits.clear()
            self._press(platform, box, "nav:wallet", "1000")
            assert box.edits, f"no in-place edit on {platform}"
            assert "کیف پول" in box.edits[0]

    def test_navigation_acknowledges_the_press(self, box) -> None:
        for platform in PLATFORMS:
            box.callbacks.clear()
            self._press(platform, box, "nav:help", "1000")
            assert box.callbacks, f"callback not acknowledged on {platform}"

    def test_unknown_callback_does_not_500(self, box) -> None:
        from django.test import Client

        for platform in PLATFORMS:
            response = Client().post(
                f"/api/v1/bridge/webhooks/{platform}/",
                data=json.dumps(
                    {
                        "update_id": 3,
                        "callback_query": {
                            "id": "cb",
                            "from": {"id": 1},
                            "data": "zzz:unknown",
                            "message": {"chat": {"id": 1}, "message_id": 1},
                        },
                    }
                ),
                content_type="application/json",
            )
            assert response.status_code == 200


class TestFileParity:
    """Uploads, downloads and the progress bar work on both platforms."""

    def test_file_action_runs_and_replies(self, box) -> None:
        from apps.files.commands import PendingActionStore, handle_document

        for platform in PLATFORMS:
            box.messages.clear()
            box.edits.clear()
            handler = _handler(platform, box)
            handler.handle_command("1", "2", "/extract")
            with patch(
                "apps.files.commands._download",
                return_value=("سلام دنیا".encode(), "a.txt", "text/plain"),
            ):
                handle_document(handler, "1", "2", {"file_id": "f1"})
            # The progress message *becomes* the answer (edited in place).
            joined = " ".join([*box.messages, *box.edits])
            assert "استخراج شد" in joined, f"extract failed on {platform}"
            assert box.edits, f"no progress updates on {platform}"
            PendingActionStore.clear("telegram", "1")

    def test_progress_bar_edits_the_same_message(self, box) -> None:
        from apps.files.commands import PendingActionStore, handle_document

        handler = _handler(TELEGRAM, box)
        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=("متن".encode(), "a.txt", "text/plain"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        # The command replies first, then a status message that is edited.
        assert any(m.startswith("⏳") for m in box.messages), "no status message sent"
        assert len(box.edits) >= 1, "status was never edited in place"
        # First the download closes at 100 %, then the tool's own stage line.
        assert box.edits[0].startswith("⏳"), "first edit should close the download"
        assert any(e.startswith("⏱️") for e in box.edits), "no tool stage shown"
        PendingActionStore.clear("telegram", "1")

    def test_binary_result_is_uploaded(self, box) -> None:
        from apps.files.commands import PendingActionStore, handle_document

        handler = _handler(TELEGRAM, box)
        handler.handle_command("1", "2", "/convert pdf")
        with patch(
            "apps.files.commands._download",
            return_value=(b"hello", "a.txt", "text/plain"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert box.uploads, "the converted file was never sent back"
        PendingActionStore.clear("telegram", "1")

    def test_size_limit_applies_to_both(self) -> None:
        from apps.files.services import MAX_FILE_SIZE

        assert MAX_FILE_SIZE == 100 * 1024 * 1024


def _handler(platform: str, outbox: Outbox):
    """Build a command handler bound to a platform and wired to ``outbox``."""
    from apps.bridge.commands import TelegramCommandHandler

    handler = TelegramCommandHandler.__new__(TelegramCommandHandler)
    handler.platform_name = platform
    handler.connector = outbox
    return handler

"""The live, in-place progress message."""

from unittest.mock import patch

import pytest

from apps.files.commands import PendingActionStore, handle_document

from .helpers import (
    make_handler,
)

pytestmark = pytest.mark.django_db


class TestProgress:
    """The live, in-place progress message."""

    def test_start_sends_a_status_message(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="پردازش x.pdf")
        progress.start("در حال دریافت فایل")
        assert stub_connector.messages
        assert "در حال دریافت فایل" in stub_connector.messages[0]
        assert "پردازش x.pdf" in stub_connector.messages[0]

    def test_update_edits_the_same_message(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.update("در حال پردازش")
        assert stub_connector.edits
        assert "در حال پردازش" in stub_connector.edits[-1]

    def test_done_marks_success(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.done("انجام شد")
        assert "✅" in stub_connector.edits[-1]

    def test_fail_marks_error(self, stub_connector) -> None:
        from apps.files.progress import Progress

        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.fail("خطای نمونه")
        assert "❌" in stub_connector.edits[-1]

    def test_error_is_never_lost_when_editing_fails(self, stub_connector) -> None:
        """If the client cannot edit, the error is sent as a real message."""
        from apps.files.progress import Progress

        def boom(*args, **kwargs):
            raise RuntimeError("cannot edit")

        stub_connector.edit_message_text = boom
        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.fail("خطای مهم")
        assert any("خطای مهم" in m for m in stub_connector.messages)

    def test_missing_message_id_does_not_crash(self, stub_connector) -> None:
        """No message id (old clients) must not raise."""
        from apps.files.progress import Progress

        stub_connector.send_message_with_id = lambda chat_id, text: ""
        progress = Progress(platform="bale", chat_id="1", title="t")
        progress.start()
        progress.update("مرحله")
        progress.done("پایان")

    def test_no_connector_is_silent(self) -> None:
        """A missing connector must not raise."""
        from unittest.mock import patch

        from apps.files.progress import Progress

        progress = Progress(platform="nope", chat_id="1", title="t")
        with patch("apps.platforms.registry.get_connector", side_effect=RuntimeError):
            progress.start()
            progress.update("x")
            progress.done("y")
            progress.fail("z")

    def test_progress_stages_are_persian(self) -> None:
        from apps.files.progress import STAGES

        assert set(STAGES) >= {"download", "process", "upload", "cached"}
        for value in STAGES.values():
            assert any("؀" <= ch <= "ۿ" for ch in value)

    def test_handle_document_reports_progress(self, stub_connector) -> None:
        """End-to-end: the status message is sent, edited and finished."""

        handler, sent = make_handler()
        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=("سلام دنیا".encode(), "a.txt", "text/plain"),
        ):
            handle_document(handler, "1", "2", {"file_id": "f1"})
        assert stub_connector.messages, "no status message was sent"
        assert stub_connector.edits, "the status message was never updated"
        PendingActionStore.clear("telegram", "1")

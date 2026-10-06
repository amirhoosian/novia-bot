"""Where the pending File Tools workflow lives, and what guarantees it gives.

Three properties are pinned here, because all three were broken when the store
was a process-local cache:

* **it is shared** — the state survives another gunicorn worker's memory, so a
  password typed after the file is still the password of that run;
* **it is single-claim** — an armed action can only be taken once, so a
  redelivered update cannot run a tool twice;
* **it cleans up after itself** — a cancelled or expired workflow leaves
  neither a row nor parked bytes behind.

The "worker switch" is simulated by clearing every entry of Django's cache: a
process-local store loses its state there, a database row does not.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.files.commands import (
    PendingActionStore,
    handle_document,
    handle_menu_label,
    handle_plain_text,
)
from apps.files.models import PendingState

from .helpers import _StubConnector, make_pdf

pytestmark = pytest.mark.django_db

PASSWORD = "1234"
PLATFORM = "bale"
USER = "42"
LABEL_LOCK = "🔒 قفل PDF"


@pytest.fixture(autouse=True)
def _clean():
    PendingActionStore.clear_all()
    yield
    PendingActionStore.clear_all()


@pytest.fixture
def connector() -> Iterator[_StubConnector]:
    """A recording connector, patched into the platform registry."""
    from unittest.mock import patch

    stub = _StubConnector()
    with patch("apps.platforms.registry.get_connector", return_value=stub):
        yield stub


@pytest.fixture
def handler(connector):
    """A real command handler whose replies land in ``connector``."""
    from apps.bridge.commands import BaleCommandHandler

    sent: list[str] = []
    real = BaleCommandHandler.__new__(BaleCommandHandler)
    real.sent = sent
    real.connector = connector
    real.send_message = lambda chat, text, **kw: sent.append(text)
    real.send_keyboard = lambda *a, **kw: None
    return real


def _upload(handler, payload: bytes, name: str = "doc.pdf") -> bool:
    """Feed bytes into the real document handler as a platform download."""
    document = {"file_id": f"fid-{name}", "file_name": name, "file_size": len(payload)}

    def _download(*_a, **_kw):
        return payload, name, "application/pdf"

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("apps.files.commands._download", _download)
        return handle_document(handler, "chat", USER, document)


def _arm(action: str, stage: str, **kwargs) -> None:
    PendingActionStore.set(PLATFORM, USER, action, "", stage, **kwargs)


# ---------------------------------------------------------------------------
# 1. Shared state — the multi-worker guarantee
# ---------------------------------------------------------------------------


class TestSharedState:
    """The workflow lives in the database, not in one worker's memory."""

    def test_it_is_a_database_row(self) -> None:
        _arm("extract", PendingActionStore.STAGE_READY)

        assert PendingState.objects.filter(
            platform=PLATFORM, user_id=USER
        ).exists(), "the pending intent must be a row every worker can read"

    def test_clearing_the_process_cache_does_not_forget_it(self) -> None:
        """The regression the old cache-backed store had."""
        _arm("extract", PendingActionStore.STAGE_READY)
        cache.clear()  # what a worker restart / another process looks like

        pending = PendingActionStore.get(PLATFORM, USER)
        assert pending is not None, "the workflow was held in process memory"
        assert pending.action == "extract"

    def test_one_row_per_user_and_platform(self) -> None:
        _arm("extract", PendingActionStore.STAGE_READY)
        _arm("convert", PendingActionStore.STAGE_READY)

        assert PendingState.objects.filter(platform=PLATFORM, user_id=USER).count() == 1
        current = PendingActionStore.get(PLATFORM, USER)
        assert current is not None and current.action == "convert"

    def test_a_worker_switch_does_not_lose_the_password_prompt(self, handler, connector) -> None:
        """THE reported bug: file on one worker, password on another."""
        handle_menu_label(handler, "chat", USER, LABEL_LOCK)
        _upload(handler, make_pdf("hello"))
        parked = PendingActionStore.get(PLATFORM, USER)
        assert (
            parked is not None and parked.stage == PendingActionStore.STAGE_ARGUMENT
        ), "the file must be parked while the password is awaited"

        cache.clear()  # the next update lands on a different worker

        handle_plain_text(handler, "chat", USER, PASSWORD)

        outputs = [u for u in connector.uploads if (u["content"] or b"")[:5] == b"%PDF-"]
        assert len(outputs) == 1, "the run must happen exactly once"
        assert not any(
            "ابزار" in m and "انتخاب" in m for m in handler.sent
        ), "the password fell through to the generic tool picker"
        assert sum("رمز" in m for m in handler.sent) == 1, "the password prompt repeated"
        assert PendingActionStore.get(PLATFORM, USER) is None, "a leftover state would loop"


# ---------------------------------------------------------------------------
# 2. Single claim — a redelivered update cannot run the tool twice
# ---------------------------------------------------------------------------


class TestSingleClaim:
    """``pop`` is a compare-and-swap, so only one caller wins."""

    def test_only_one_caller_can_take_the_action(self) -> None:
        _arm("extract", PendingActionStore.STAGE_READY)

        first = PendingActionStore.pop(PLATFORM, USER)
        second = PendingActionStore.pop(PLATFORM, USER)

        assert first is not None and first.action == "extract"
        assert second is None, "a second worker must not be able to claim it again"

    def test_a_stale_version_cannot_overwrite_a_fresher_one(self) -> None:
        _arm("extract", PendingActionStore.STAGE_READY)
        stale = PendingState.objects.get(platform=PLATFORM, user_id=USER)
        _arm("convert", PendingActionStore.STAGE_READY)  # a newer write wins

        from apps.files.state import PendingActionStore as Store

        assert Store._cas(stale, action="extract") is False, "the stale write must lose"
        current = PendingActionStore.get(PLATFORM, USER)
        assert current is not None and current.action == "convert"

    def test_a_redelivered_upload_does_not_run_the_tool_again(self, handler, connector) -> None:
        handle_menu_label(handler, "chat", USER, LABEL_LOCK)
        _upload(handler, make_pdf("hello"))
        handle_plain_text(handler, "chat", USER, PASSWORD)
        runs = len(connector.uploads)
        assert runs == 1, "the first run must produce one file"

        # The very same update is delivered a second time (Telegram retry).
        _upload(handler, make_pdf("hello"))

        assert len(connector.uploads) == runs, "a redelivered upload ran the tool again"


# ---------------------------------------------------------------------------
# 3. /merge batch — parked on disk, shared, and reclaimed
# ---------------------------------------------------------------------------


class TestMergeBatch:
    """The batch rides on the same row and must survive a worker switch."""

    def test_parts_survive_a_worker_switch(self) -> None:
        PendingActionStore.add_merge_part(PLATFORM, USER, ("a.pdf", b"%PDF-a"))
        PendingActionStore.add_merge_part(PLATFORM, USER, ("b.pdf", b"%PDF-b"))
        cache.clear()

        assert PendingActionStore.merge_count(PLATFORM, USER) == 2
        parts = PendingActionStore.pop_merge_parts(PLATFORM, USER)
        assert [name for name, _ in parts] == ["a.pdf", "b.pdf"]
        assert [data for _, data in parts] == [b"%PDF-a", b"%PDF-b"]

    def test_forgetting_the_intent_keeps_the_batch(self) -> None:
        PendingActionStore.add_merge_part(PLATFORM, USER, ("a.pdf", b"%PDF-a"))
        _arm("merge", PendingActionStore.STAGE_READY)

        assert PendingActionStore.pop(PLATFORM, USER) is not None
        assert PendingActionStore.merge_count(PLATFORM, USER) == 1

    def test_popped_bytes_are_deleted_from_disk(self) -> None:
        PendingActionStore.add_merge_part(PLATFORM, USER, ("a.pdf", b"%PDF-a"))
        row = PendingState.objects.get(platform=PLATFORM, user_id=USER)
        path = Path(row.merge_parts[0]["path"])
        assert path.is_file()

        PendingActionStore.pop_merge_parts(PLATFORM, USER)

        assert not path.exists(), "the parked bytes leaked onto the disk"

    def test_a_missing_part_is_skipped_instead_of_failing_the_batch(self) -> None:
        PendingActionStore.add_merge_part(PLATFORM, USER, ("a.pdf", b"%PDF-a"))
        PendingActionStore.add_merge_part(PLATFORM, USER, ("b.pdf", b"%PDF-b"))
        row = PendingState.objects.get(platform=PLATFORM, user_id=USER)
        Path(row.merge_parts[0]["path"]).unlink()

        parts = PendingActionStore.pop_merge_parts(PLATFORM, USER)

        assert [name for name, _ in parts] == ["b.pdf"]


# ---------------------------------------------------------------------------
# 4. Lifecycle — cancel and expiry leave nothing behind
# ---------------------------------------------------------------------------


class TestLifecycle:
    """A closed workflow must not consume any later input."""

    def test_a_cancelled_workflow_consumes_nothing(self, handler) -> None:
        handle_menu_label(handler, "chat", USER, LABEL_LOCK)
        assert PendingActionStore.get(PLATFORM, USER) is not None

        PendingActionStore.clear(PLATFORM, USER)  # what ❌ بستن does

        assert PendingActionStore.get(PLATFORM, USER) is None
        assert (
            handle_plain_text(handler, "chat", USER, PASSWORD) is False
        ), "a cancelled workflow must not swallow the user's next message"

    def test_an_expired_workflow_is_reaped_with_its_parked_bytes(self) -> None:
        PendingActionStore.add_merge_part(PLATFORM, USER, ("a.pdf", b"%PDF-a"))
        PendingActionStore.set(PLATFORM, USER, "merge")
        row = PendingState.objects.get(platform=PLATFORM, user_id=USER)
        path = Path(row.merge_parts[0]["path"])
        PendingState.objects.filter(pk=row.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        assert PendingActionStore.merge_count(PLATFORM, USER) == 0
        assert not PendingState.objects.filter(pk=row.pk).exists(), "the row outlived its TTL"
        assert not path.exists(), "expired bytes were left on the disk"

    def test_notify_once_is_remembered_by_the_row(self) -> None:
        assert PendingActionStore.notify_once(PLATFORM, USER) is True
        cache.clear()
        assert PendingActionStore.notify_once(PLATFORM, USER) is False

    def test_a_cancelled_workflow_does_not_swallow_the_next_upload(
        self, handler, connector
    ) -> None:
        """Cancel, then send a file: the file-first flow must start, not error."""
        handle_menu_label(handler, "chat", USER, LABEL_LOCK)
        PendingActionStore.clear(PLATFORM, USER)

        assert _upload(handler, make_pdf("hello")) is True
        pending = PendingActionStore.get(PLATFORM, USER)
        assert (
            pending is not None and pending.stage == PendingActionStore.STAGE_FILE
        ), "the new upload must be remembered for the tool the user picks next"
        assert not connector.uploads, "a cancelled run must not produce output"

    def test_rapid_repeated_answers_run_the_tool_only_once(self, handler, connector) -> None:
        """A message delivered several times claims the run a single time."""
        handle_menu_label(handler, "chat", USER, LABEL_LOCK)
        _upload(handler, make_pdf("hello"))

        answers = [handle_plain_text(handler, "chat", USER, PASSWORD) for _ in range(3)]

        assert answers[0] is True, "the first answer must run the tool"
        assert answers[1:] == [False, False], "later copies must find nothing to claim"
        assert len(connector.uploads) == 1, "the tool ran more than once"

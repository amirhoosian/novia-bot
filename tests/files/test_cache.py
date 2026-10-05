"""Short-lived cache so repeated operations skip the slow job."""

from unittest.mock import patch

import pytest

from apps.files.commands import PendingActionStore, handle_document

from .helpers import (
    make_handler,
)

pytestmark = pytest.mark.django_db


class TestResultCache:
    """Repeated operations on the same file are served from cache."""

    def test_digest_is_stable(self) -> None:
        from apps.files.cache import file_digest

        assert file_digest(b"abc") == file_digest(b"abc")
        assert file_digest(b"abc") != file_digest(b"abd")
        assert len(file_digest(b"abc")) == 64

    def test_miss_returns_none(self) -> None:
        from apps.files.cache import get

        assert get(user_id="1", platform="bale", file_hash="x" * 64, command="extract") is None

    def test_store_then_get_text(self, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        result = FileResult(text="سلام", summary="متن استخراج شد")
        store(
            user_id="1",
            platform="bale",
            file_hash="a" * 64,
            command="extract",
            result=result,
        )
        entry = get(user_id="1", platform="bale", file_hash="a" * 64, command="extract")
        assert entry is not None
        assert entry.text == "سلام"
        assert entry.summary == "متن استخراج شد"

    def test_store_then_get_binary(self, settings, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        settings.MEDIA_ROOT = str(tmp_path)
        store(
            user_id="1",
            platform="bale",
            file_hash="b" * 64,
            command="convert",
            result=FileResult(
                data=b"%PDF-1.4",
                filename="out.pdf",
                mime_type="application/pdf",
                summary="تبدیل شد",
            ),
        )
        entry = get(user_id="1", platform="bale", file_hash="b" * 64, command="convert")
        assert entry is not None
        assert entry.data == b"%PDF-1.4"
        assert entry.to_result().filename == "out.pdf"

    def test_different_commands_do_not_collide(self, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="c" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert get(user_id="1", platform="bale", file_hash="c" * 64, command="convert") is None

    def test_different_users_do_not_collide(self) -> None:
        from apps.files.cache import get, store
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="d" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert get(user_id="2", platform="bale", file_hash="d" * 64, command="extract") is None

    def test_expired_entry_is_a_miss(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        from apps.files.cache import get, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="e" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        ProcessedFile.objects.update(created_at=timezone.now() - timedelta(hours=3))
        assert get(user_id="1", platform="bale", file_hash="e" * 64, command="extract") is None

    def test_missing_file_on_disk_is_a_miss(self, settings, tmp_path) -> None:
        from apps.files.cache import get, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        settings.MEDIA_ROOT = str(tmp_path)
        store(
            user_id="1",
            platform="bale",
            file_hash="f" * 64,
            command="convert",
            result=FileResult(data=b"xx", filename="o.pdf", mime_type="application/pdf"),
        )
        from pathlib import Path

        for path in ProcessedFile.objects.values_list("result_path", flat=True):
            Path(path).unlink()
        assert get(user_id="1", platform="bale", file_hash="f" * 64, command="convert") is None
        assert not ProcessedFile.objects.exists()

    def test_purge_expired(self) -> None:
        from datetime import timedelta

        from django.utils import timezone

        from apps.files.cache import purge_expired, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="9" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        ProcessedFile.objects.update(created_at=timezone.now() - timedelta(hours=5))
        assert purge_expired() == 1
        assert not ProcessedFile.objects.exists()

    def test_purge_keeps_fresh_rows(self) -> None:
        from apps.files.cache import purge_expired, store
        from apps.files.models import ProcessedFile
        from apps.files.services import FileResult

        store(
            user_id="1",
            platform="bale",
            file_hash="8" * 64,
            command="extract",
            result=FileResult(text="A", summary="A"),
        )
        assert purge_expired() == 0
        assert ProcessedFile.objects.exists()

    def test_second_run_is_served_from_cache(self, stub_connector) -> None:
        """The second identical upload skips the slow job."""

        handler, sent = make_handler()
        payload = "سلام دنیا".encode()
        calls = {"n": 0}

        import apps.files.commands as fc

        real_run = fc.run_file_action

        def counting(action, data, filename="", argument=""):
            calls["n"] += 1
            return real_run(action, data, filename, argument)

        with patch.object(fc, "run_file_action", counting):
            with patch(
                "apps.files.commands._download", return_value=(payload, "a.txt", "text/plain")
            ):
                handler.handle_command("1", "2", "/extract")
                handle_document(handler, "1", "2", {"file_id": "f1"})
                assert calls["n"] == 1
                sent.clear()
                handler.handle_command("1", "2", "/extract")
                handle_document(handler, "1", "2", {"file_id": "f1"})
        assert calls["n"] == 1, "the cached result was not reused"
        PendingActionStore.clear("telegram", "1")

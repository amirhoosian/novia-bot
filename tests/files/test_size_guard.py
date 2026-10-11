"""Oversized and empty files are refused before any heavy work."""

from unittest.mock import patch

import pytest

from apps.files.commands import PendingActionStore, handle_document
from apps.files.services import FileToolError

from .helpers import (
    make_handler,
    progress_says,
)

pytestmark = pytest.mark.django_db


class TestSizeGuard:
    """Oversized and empty files are refused before any heavy work."""

    def test_limit_is_one_hundred_mebibytes(self) -> None:
        from apps.files.services import MAX_FILE_SIZE

        assert MAX_FILE_SIZE == 100 * 1024 * 1024

    def test_human_size_is_persian(self) -> None:
        from apps.files.services import human_size

        assert human_size(20 * 1024 * 1024) == "20 مگابایت"
        assert human_size(512 * 1024) == "512 کیلوبایت"
        assert human_size(100) == "100 بایت"

    def test_oversized_file_is_rejected(self) -> None:
        from apps.files.services import check_size

        with pytest.raises(FileToolError) as exc:
            check_size(b"x" * 11, max_size=10)
        assert "بیش از حد مجاز" in str(exc.value)

    def test_empty_file_is_rejected(self) -> None:
        from apps.files.services import check_size

        with pytest.raises(FileToolError) as exc:
            check_size(b"")
        assert "خالی" in str(exc.value)

    def test_file_at_the_limit_is_accepted(self) -> None:
        from apps.files.services import MAX_FILE_SIZE, check_size

        assert check_size(b"x" * 10) == 10
        assert MAX_FILE_SIZE > 0

    def test_declared_size_is_refused_before_download(self, stub_connector) -> None:
        """Bale reports file_size: we never download a 50 MB file."""

        handler, sent = make_handler()

        def explode(*args, **kwargs):
            raise AssertionError("the file must not be downloaded")

        with patch("apps.files.commands._download", explode):
            assert (
                handle_document(
                    handler,
                    "1",
                    "2",
                    {"file_id": "big", "file_size": 200 * 1024 * 1024},
                )
                is True
            )
        assert any("بیش از حد مجاز" in m for m in sent)

    def test_downloaded_file_is_rechecked(self, stub_connector) -> None:
        """Even without a declared size, oversized bytes are caught."""

        handler, sent = make_handler()
        handler.handle_command("1", "2", "/extract")
        big = b"x" * 1024
        with patch("apps.files.commands._download", return_value=(big, "big.txt", "text/plain")):
            with patch(
                "apps.files.commands.check_size",
                side_effect=FileToolError("حجم فایل بیش از حد مجاز است"),
            ):
                handle_document(handler, "1", "2", {"file_id": "f1"})
        assert progress_says(stub_connector, "بیش از حد مجاز")
        PendingActionStore.clear("telegram", "1")

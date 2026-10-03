"""``/download <url>``: URL validation, size checks, progress and delivery."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apps.files.remote import (
    MAX_DOWNLOAD_BYTES,
    RemoteError,
    fetch_url,
    filename_from,
    validate_url,
)

pytestmark = pytest.mark.django_db


class FakeResponse:
    """Minimal ``requests.Response`` stand-in for the injected ``get``."""

    def __init__(
        self,
        body: bytes = b"payload",
        *,
        url: str = "https://example.com/report.pdf",
        status: int = 200,
        headers: dict | None = None,
    ) -> None:
        self._body = body
        self.url = url
        self.status_code = status
        self.headers = headers or {"content-type": "application/pdf"}
        self.closed = False

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc) -> None:
        self.closed = True

    def iter_content(self, chunk_size: int = 1024):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start : start + chunk_size]


def requester(response: FakeResponse):
    """Build an ``get`` stand-in that always returns ``response``."""
    return MagicMock(return_value=response)


class TestValidateUrl:
    """Unsafe links never reach the network."""

    @pytest.mark.parametrize(
        "url", ["ftp://example.com/a", "file:///etc/passwd", "javascript:alert(1)"]
    )
    def test_only_http_and_https(self, url: str) -> None:
        with pytest.raises(RemoteError):
            validate_url(url)

    def test_credentials_in_the_url_are_refused(self) -> None:
        with pytest.raises(RemoteError):
            validate_url("https://user:pass@example.com/a")

    def test_empty_url(self) -> None:
        with pytest.raises(RemoteError):
            validate_url("   ")

    @pytest.mark.parametrize("url", ["http://127.0.0.1/x", "http://10.0.0.5/x", "http://[::1]/x"])
    def test_private_literals_are_refused(self, url: str) -> None:
        with pytest.raises(RemoteError):
            validate_url(url)

    def test_dns_answering_private_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "socket.getaddrinfo",
            lambda host, port: [(2, 1, 6, "", ("127.0.0.1", 0))],
        )
        with pytest.raises(RemoteError):
            validate_url("https://internal.example.com/a")

    def test_unresolvable_host(self, monkeypatch) -> None:
        import socket

        def boom(*args, **kwargs):
            raise socket.gaierror("NXDOMAIN")

        monkeypatch.setattr("socket.getaddrinfo", boom)
        with pytest.raises(RemoteError):
            validate_url("https://nope.invalid/a")

    def test_public_address_passes(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "socket.getaddrinfo",
            lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))],
        )
        assert validate_url("https://example.com/a?b=1") == "https://example.com/a?b=1"


class TestFilename:
    """The saved name comes from the header, then the path — never raw."""

    def test_content_disposition_wins(self) -> None:
        name = filename_from("https://example.com/x", 'attachment; filename="گزارش.pdf"')
        assert name.endswith(".pdf")

    def test_url_path_is_used_when_no_header(self) -> None:
        assert filename_from("https://example.com/files/report.pdf") == "report.pdf"

    def test_hostile_names_are_neutralised(self) -> None:
        assert "/" not in filename_from("https://example.com/", "../../etc/passwd")
        assert filename_from("https://example.com/", "") == "download.bin"


class TestFetch:
    """Streaming, size caps and progress reporting."""

    def test_successful_download_returns_bytes_name_and_mime(self) -> None:
        content, name, mime = fetch_url(
            "https://example.com/report.pdf", get=requester(FakeResponse())
        )
        assert content == b"payload"
        assert name == "report.pdf"
        assert mime == "application/pdf"

    def test_progress_is_reported(self) -> None:
        calls: list[tuple[int, int, int]] = []
        fetch_url(
            "https://example.com/report.pdf",
            progress_cb=lambda p, r, t: calls.append((p, r, t)),
            get=requester(FakeResponse(b"x" * 10_000, headers={"content-length": "10000"})),
        )
        assert calls, "no progress was reported"
        percent, received, total = calls[0]
        assert 0 < percent < 100
        assert received == total == 10_000

    def test_declared_size_over_the_cap_is_refused_before_reading(self) -> None:
        with pytest.raises(RemoteError) as err:
            fetch_url(
                "https://example.com/big.zip",
                get=requester(
                    FakeResponse(b"", headers={"content-length": str(MAX_DOWNLOAD_BYTES + 1)})
                ),
            )
        assert "سقف" in str(err.value)

    def test_lying_stream_is_cut_at_the_cap(self) -> None:
        with pytest.raises(RemoteError):
            fetch_url(
                "https://example.com/big.bin",
                max_bytes=1024,
                get=requester(FakeResponse(b"x" * 4096)),
            )

    def test_http_error_status(self) -> None:
        with pytest.raises(RemoteError) as err:
            fetch_url("https://example.com/gone", get=requester(FakeResponse(status=404)))
        assert "404" in str(err.value)

    def test_empty_body(self) -> None:
        with pytest.raises(RemoteError):
            fetch_url("https://example.com/empty", get=requester(FakeResponse(b"")))

    def test_redirect_landing_on_a_private_host_is_refused(self) -> None:
        with pytest.raises(RemoteError):
            fetch_url(
                "https://example.com/ok",
                get=requester(FakeResponse(url="http://192.168.1.10/secret")),
            )

    def test_transport_errors_are_wrapped(self) -> None:
        import requests

        broken = MagicMock(side_effect=requests.ConnectionError("refused"))
        with pytest.raises(RemoteError):
            fetch_url("https://example.com/a", get=broken)

    def test_the_response_is_closed(self) -> None:
        response = FakeResponse()
        fetch_url("https://example.com/a", get=requester(response))
        assert response.closed is True


class TestDownloadCommand:
    """The command itself: usage, flag, progress and delivery."""

    @pytest.fixture
    def handler(self):
        from apps.bridge.commands import BaleCommandHandler

        instance = BaleCommandHandler.__new__(BaleCommandHandler)
        instance.sent: list[str] = []
        instance.send_message = lambda chat_id, text: instance.sent.append(text)  # type: ignore[method-assign]
        return instance

    def test_usage_without_a_link(self, handler) -> None:
        from apps.files.remote import handle_download

        handle_download(handler, "1", "42", "/download")
        assert handler.sent and "/download" in handler.sent[0]

    def test_flag_off_reports_it(self, handler, monkeypatch) -> None:
        from apps.files.remote import handle_download
        from config.feature_flags import FEATURE_FLAGS

        monkeypatch.setitem(FEATURE_FLAGS, "URL_UPLOADER", False)
        handle_download(handler, "1", "42", "/download https://example.com/a")
        assert "غیرفعال" in handler.sent[0]

    def test_command_reaches_the_downloader(self, handler) -> None:
        """``/download`` is registered like every other file command."""
        from apps.files.remote import handle_download

        connector = MagicMock()
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            with patch("apps.files.remote.fetch_url") as fetch:
                fetch.return_value = (b"data", "a.pdf", "application/pdf")
                with patch("apps.files.commands._deliver") as deliver:
                    handle_download(handler, "1", "42", "/download https://example.com/a.pdf")
        fetch.assert_called_once()
        assert deliver.call_args.kwargs["result"].data == b"data"

    def test_fetch_failure_is_shown_not_raised(self, handler) -> None:
        from apps.files.remote import handle_download

        connector = MagicMock()
        with patch("apps.platforms.registry.get_connector", return_value=connector):
            with patch("apps.files.remote.fetch_url", side_effect=RemoteError("خطا")):
                handle_download(handler, "1", "42", "/download https://example.com/a")
        # The status message carries the reason; nothing escaped as a traceback.
        assert connector.send_message.called or connector.edit_message_text.called

    def test_download_is_routed_by_the_command_table(self) -> None:
        from apps.bridge.commands import BaleCommandHandler

        handler = BaleCommandHandler.__new__(BaleCommandHandler)
        handler.send_message = lambda chat_id, text: None  # type: ignore[method-assign]
        with patch("apps.files.remote.handle_download") as target:
            handler.handle_command("1", "42", "/download https://example.com/x")
        target.assert_called_once()

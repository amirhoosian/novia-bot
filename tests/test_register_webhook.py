"""Tests for the register_webhook management command."""

from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError


@pytest.fixture
def bale_env(monkeypatch):
    """Provide the env the command reads."""
    monkeypatch.setenv("BALE_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("BALE_API_BASE", "https://tapi.bale.ai/")
    return monkeypatch


def _response(ok: bool = True, **result) -> MagicMock:
    """Build a fake requests response."""
    resp = MagicMock()
    resp.json.return_value = {"ok": ok, "result": result}
    resp.raise_for_status.return_value = None
    return resp


def test_status_prints_current_webhook(bale_env, capsys) -> None:
    with patch("apps.core.management.commands.register_webhook.requests") as req:
        req.get.return_value = _response(
            url="https://t.run.pinggy-free.link/x/", pending_update_count=3
        )
        call_command("register_webhook", "--status")
    out = capsys.readouterr().out
    assert "https://t.run.pinggy-free.link/x/" in out
    assert "Pending updates: 3" in out


def test_register_appends_webhook_path(bale_env) -> None:
    with patch("apps.core.management.commands.register_webhook.requests") as req:
        req.post.return_value = _response()
        call_command("register_webhook", "https://t.run.pinggy-free.link")
    body = req.post.call_args.kwargs["json"]
    assert body["url"] == "https://t.run.pinggy-free.link/api/v1/bridge/webhooks/bale/"
    assert body["drop_pending_updates"] is False


def test_register_keeps_full_url_and_drops_pending(bale_env) -> None:
    full = "https://t.run.pinggy-free.link/api/v1/bridge/webhooks/bale/"
    with patch("apps.core.management.commands.register_webhook.requests") as req:
        req.post.return_value = _response()
        call_command("register_webhook", full, "--drop-pending")
    body = req.post.call_args.kwargs["json"]
    assert body["url"] == full
    assert body["drop_pending_updates"] is True


def test_register_without_token_fails(bale_env) -> None:
    bale_env.delenv("BALE_BOT_TOKEN")
    with pytest.raises(CommandError):
        call_command("register_webhook", "https://example.com")


def test_register_rejects_bale_error(bale_env) -> None:
    with patch("apps.core.management.commands.register_webhook.requests") as req:
        req.post.return_value = _response(ok=False, description="Bad Request")
        with pytest.raises(CommandError):
            call_command("register_webhook", "https://example.com")

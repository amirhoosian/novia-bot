"""Tests for the multi-key AI gateway: LRU pick, 429 failover and key CRUD.

The gateway's contract has three halves, each pinned here:

* **selection** — never-used keys first, cooling/inactive keys skipped;
* **failover** — a 429 cools the key and the next one answers, a dead key is
  skipped without a cooldown, and "every key failed" is a Persian error;
* **boundaries** — the raw secret never leaves the database, every admin
  mutation is owner-only with a mandatory reason, and the conversation store
  is untouched no matter which key answered.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import Client
from django.utils import timezone

from apps.adminpanel.models import AdminAuditLog
from apps.adminpanel.webapi import reset_rate_limits
from apps.ai.models import AIKey
from apps.ai.services import candidate_keys, chat, pick_key
from apps.chat.models import ChatMessage
from config.feature_flags import FEATURE_FLAGS
from services.ai import AIMessage, AIResponse, AIServiceError
from services.chat import ChatService
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN, make_init_data

pytestmark = pytest.mark.django_db

KEYS = "/api/v1/admin/ai/keys/"
KEYS_UPDATE = "/api/v1/admin/ai/keys/update/"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """The shared admin limiter must not leak between tests."""
    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
def env(monkeypatch):
    """Pin the platform, admin id and bot token used by every request."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return TOKEN


@pytest.fixture
def client():
    """A Django test client."""
    return Client()


def make_key(label: str, **kwargs) -> AIKey:
    """Create one key with a recognizable secret unless overridden.

    Args:
        label: Human label (also shapes the default secret).
        **kwargs: Any :class:`~apps.ai.models.AIKey` field.

    Returns:
        The created row.
    """
    kwargs.setdefault("api_key", f"sk-{label}-0123456789abcdefghijkl")
    return AIKey.objects.create(label=label, **kwargs)


def user_messages(text: str = "سلام") -> list[AIMessage]:
    """A minimal message list for gateway calls."""
    return [AIMessage(role="user", content=text)]


def owner_get(client, url: str, user_id: str | None = None):
    """GET ``url`` with a signed initData header (owner by default)."""
    reset_rate_limits()
    return client.get(url, HTTP_X_INIT_DATA=make_init_data(int(user_id or OWNER)))


def owner_post(client, url: str, payload: dict, user_id: str | None = None):
    """POST ``json`` to ``url`` with a signed initData header."""
    reset_rate_limits()
    return client.post(
        url,
        data=json.dumps(payload),
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(int(user_id or OWNER)),
    )


# --- selection ------------------------------------------------------------


class TestKeyPick:
    """LRU order: never-used first, cooling and inactive keys skipped."""

    def test_prefers_key_never_used(self):
        first = make_key("first")
        second = make_key("second")
        assert pick_key() == first
        first.last_used_at = timezone.now()
        first.save()
        assert pick_key() == second

    def test_least_recently_used_wins(self):
        older = make_key("older")
        newer = make_key("newer")
        base = timezone.now()
        older.last_used_at = base - timedelta(minutes=5)
        older.save()
        newer.last_used_at = base
        newer.save()
        assert pick_key() == older

    def test_rate_limited_key_is_skipped(self):
        hot = make_key("hot", rate_limited_until=timezone.now() + timedelta(seconds=30))
        cold = make_key("cold")
        assert pick_key() == cold
        # Cooldown expired → usable again (never used, so it leads the LRU).
        hot.rate_limited_until = timezone.now() - timedelta(seconds=1)
        hot.save()
        assert pick_key() == hot

    def test_inactive_key_is_never_picked(self):
        make_key("off", active=False)
        make_key("on")
        chosen = pick_key()
        assert chosen is not None
        assert chosen.label == "on"
        assert [key.label for key in candidate_keys()] == ["on"]


# --- failover -------------------------------------------------------------


class TestFailover:
    """A failing key cools down (429) or is skipped (dead) — the call still lands."""

    def test_429_fails_over_to_next_key(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key")
        first = make_key("first")
        second = make_key("second")
        ok = AIResponse(content="پاسخ", model="deepseek-chat")
        with patch(
            "services.ai.AIService.chat",
            autospec=True,
            side_effect=[AIServiceError("AI API error 429: rate limit exceeded"), ok],
        ) as mocked:
            response = chat(user_messages())
        assert response.content == "پاسخ"
        assert mocked.call_count == 2
        # LRU order: the never-used first key was tried first.
        assert [call.args[0].api_key for call in mocked.call_args_list] == [
            first.api_key,
            second.api_key,
        ]
        first.refresh_from_db()
        second.refresh_from_db()
        assert first.rate_limited_until is not None
        assert first.rate_limited_until > timezone.now()
        assert first.fail_count == 1
        assert second.last_used_at is not None
        assert second.fail_count == 0

    def test_dead_key_skips_without_cooldown(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key")
        dead = make_key("dead")
        alive = make_key("alive")
        ok = AIResponse(content="ok", model="deepseek-chat")
        with patch(
            "services.ai.AIService.chat",
            autospec=True,
            side_effect=[AIServiceError("AI API error 401: invalid api key"), ok],
        ) as mocked:
            response = chat(user_messages())
        assert response.content == "ok"
        assert mocked.call_count == 2
        dead.refresh_from_db()
        alive.refresh_from_db()
        assert dead.rate_limited_until is None  # auth errors never cool down
        assert dead.fail_count == 1
        assert dead.active is True  # the gateway never deactivates a key
        assert alive.last_used_at is not None

    def test_all_keys_failing_raises_persian_error(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key")
        make_key("a")
        make_key("b")
        boom = AIServiceError("AI API error 500: upstream exploded")
        with patch("services.ai.AIService.chat", autospec=True, side_effect=boom):
            with pytest.raises(AIServiceError) as excinfo:
                chat(user_messages())
        message = str(excinfo.value)
        assert "کلید" in message
        assert any("\u0600" <= char <= "\u06ff" for char in message)


# --- env fallback and the flag -------------------------------------------


class TestEnvFallback:
    """No stored keys → the legacy env credential, flag off → legacy path."""

    def test_no_db_keys_uses_env_key(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key-123")
        assert AIKey.objects.count() == 0
        with patch("services.ai.AIService.chat", autospec=True) as mocked:
            mocked.return_value = AIResponse(content="env", model="deepseek-chat")
            response = chat(user_messages())
        assert response.content == "env"
        mocked.assert_called_once()
        assert mocked.call_args.args[0].api_key == "env-key-123"

    def test_flag_off_uses_legacy_env_path(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key-123")
        monkeypatch.setitem(FEATURE_FLAGS, "AI_GATEWAY", False)
        make_key("db-key")  # stored keys are ignored while the flag is off
        with (
            patch("services.ai.AIService.__init__", return_value=None) as init,
            patch("services.ai.AIService.chat", autospec=True) as mocked,
        ):
            mocked.return_value = AIResponse(content="legacy", model="deepseek-chat")
            response = chat(user_messages())
        assert response.content == "legacy"
        # Env config: constructed with no explicit credential at all.
        assert init.call_args.kwargs == {}
        mocked.assert_called_once()


# --- context preservation -------------------------------------------------


class TestContextPreservation:
    """The gateway never reads or writes the conversation store."""

    def test_history_is_untouched_by_a_rotated_call(self, monkeypatch):
        monkeypatch.setenv("AI_API_KEY", "env-key")
        make_key("only")
        ChatService.append(platform=PLATFORM, platform_user_id="77", role="user", content="قبلی")
        before = [
            (m.role, m.content)
            for m in ChatService.get_history(platform=PLATFORM, platform_user_id="77", limit=50)
        ]
        with patch("services.ai.AIService.chat", autospec=True) as mocked:
            mocked.return_value = AIResponse(content="پاسخ", model="deepseek-chat")
            chat(user_messages("تازه"))
        after = [
            (m.role, m.content)
            for m in ChatService.get_history(platform=PLATFORM, platform_user_id="77", limit=50)
        ]
        assert after == before
        assert ChatMessage.objects.filter(platform=PLATFORM, platform_user_id="77").count() == 1
        # The rotated key was used — the history was not.
        assert AIKey.objects.get(label="only").last_used_at is not None


# --- admin CRUD API -------------------------------------------------------


class TestKeyAdminApi:
    """Owner-only key CRUD: masked rows, mandatory reason, audit trail."""

    def test_get_returns_masked_rows_and_never_raw_key(self, env, client):
        make_key("primary", api_key="sk-secret-abcdefghijklmnop")
        res = owner_get(client, KEYS)
        assert res.status_code == 200
        data = res.json()
        assert data["ok"] is True
        assert len(data["keys"]) == 1
        row = data["keys"][0]
        assert row["masked"] == "sk-sec…mnop"
        assert row["provider"] == "deepseek"
        assert row["model"] == ""
        assert row["active"] is True
        assert row["fail_count"] == 0
        assert "sk-secret-abcdefghijklmnop" not in res.content.decode()

    def test_create_requires_reason_and_returns_masked(self, env, client):
        no_reason = owner_post(client, KEYS, {"label": "primary", "api_key": "sk-1234567890abcd"})
        assert no_reason.status_code == 400
        res = owner_post(
            client,
            KEYS,
            {
                "label": "primary",
                "api_key": "sk-abcdefghijklmnop",
                "provider": "openai",
                "model": "gpt-4o-mini",
                "reason": "افزودن کلید دوم",
            },
        )
        assert res.status_code == 200
        data = res.json()
        assert data["ok"] is True
        assert data["key"]["masked"] == "sk-abc…mnop"
        assert "sk-abcdefghijklmnop" not in res.content.decode()
        key = AIKey.objects.get(label="primary")
        assert key.provider == "openai"
        assert key.model_name == "gpt-4o-mini"
        assert AdminAuditLog.objects.filter(action="aikey_cfg").exists()

    def test_raw_key_never_in_get_after_create(self, env, client):
        raw = "sk-live-verysecretvalue123456"
        created = owner_post(
            client, KEYS, {"label": "prod", "api_key": raw, "reason": "add prod key"}
        )
        assert created.status_code == 200
        res = owner_get(client, KEYS)
        body = res.content.decode()
        assert raw not in body
        assert res.json()["keys"][0]["masked"] != raw

    def test_non_owner_and_missing_signature_are_forbidden(self, env, client):
        assert client.get(KEYS).status_code == 403
        assert owner_get(client, KEYS, user_id="4242").status_code == 403
        denied = owner_post(
            client,
            KEYS,
            {"label": "x", "api_key": "sk-1234567890", "reason": "بدون دسترسی"},
            user_id="4242",
        )
        assert denied.status_code == 403
        assert AIKey.objects.count() == 0

    def test_toggle_flips_active_and_delete_removes(self, env, client):
        key = make_key("toggle-me")
        toggled = owner_post(
            client, KEYS_UPDATE, {"id": key.pk, "action": "toggle", "reason": "تغییر وضعیت"}
        )
        assert toggled.status_code == 200
        key.refresh_from_db()
        assert key.active is False
        deleted = owner_post(
            client, KEYS_UPDATE, {"id": key.pk, "action": "delete", "reason": "حذف کلید"}
        )
        assert deleted.status_code == 200
        assert not AIKey.objects.filter(pk=key.pk).exists()
        assert AdminAuditLog.objects.filter(action="aikey_cfg").count() == 2

    def test_unknown_id_action_or_reason_is_400(self, env, client):
        key = make_key("x")
        bad_action = owner_post(
            client, KEYS_UPDATE, {"id": key.pk, "action": "explode", "reason": "r"}
        )
        assert bad_action.status_code == 400
        bad_id = owner_post(client, KEYS_UPDATE, {"id": 999999, "action": "toggle", "reason": "r"})
        assert bad_id.status_code == 400
        bad_type = owner_post(client, KEYS_UPDATE, {"id": "abc", "action": "toggle", "reason": "r"})
        assert bad_type.status_code == 400
        no_reason = owner_post(client, KEYS_UPDATE, {"id": key.pk, "action": "toggle"})
        assert no_reason.status_code == 400
        key.refresh_from_db()
        assert key.active is True

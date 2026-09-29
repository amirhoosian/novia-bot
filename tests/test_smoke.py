"""Smoke tests: project boots, URLs resolve, disabled features stay disabled."""

import pytest
from django.urls import NoReverseMatch, Resolver404, resolve, reverse


def test_root_urlconf_loads() -> None:
    """The admin and the Bale webhook must be wired in the root URLconf."""
    assert resolve("/admin/").url_name == "index"
    assert reverse("bridge-webhook-bale") == "/api/v1/bridge/webhooks/bale/"


def test_bridge_bale_webhook_resolves() -> None:
    """The Bale webhook must always be available in v1."""
    assert resolve("/api/v1/bridge/webhooks/bale/").url_name == "bridge-webhook-bale"


def test_healthz_endpoint() -> None:
    """Health check endpoint must be available."""
    assert resolve("/api/v1/bridge/healthz/").url_name == "bridge-healthz"
    from django.test import Client

    client = Client()
    resp = client.get("/api/v1/bridge/healthz/")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["service"] == "nodia-bot"
    assert resp.json()["platform"] == "bale"


def test_disabled_jwt_endpoints_are_not_wired() -> None:
    """[DISABLED:JWT_API] /api/v1/accounts/ must be absent while the flag is off."""
    from config.feature_flags import FEATURE_FLAGS

    with pytest.raises(Resolver404):
        resolve("/api/v1/accounts/login/")
    if not FEATURE_FLAGS["JWT_API"]:
        with pytest.raises(NoReverseMatch):
            reverse("accounts-login")


def test_disabled_file_transfer_endpoints_are_not_wired() -> None:
    """[DISABLED:FILE_TRANSFER] relay/list endpoints must be absent while off."""
    from config.feature_flags import FEATURE_FLAGS

    if FEATURE_FLAGS["FILE_TRANSFER"]:
        assert reverse("bridge-relay-file") == "/api/v1/bridge/relay-file/"
    else:
        with pytest.raises(Resolver404):
            resolve("/api/v1/bridge/relay-file/")
        with pytest.raises(Resolver404):
            resolve("/api/v1/bridge/transfers/")


def test_telegram_webhook_is_always_wired() -> None:
    """Telegram is the primary platform, so its route is unconditional."""
    resolved = resolve("/api/v1/bridge/webhooks/telegram/")
    assert resolved.view_name == "bridge-webhook-telegram"
    assert reverse("bridge-webhook-telegram") == "/api/v1/bridge/webhooks/telegram/"


def test_disabled_platform_webhooks_are_not_wired() -> None:
    """[DISABLED:TELEGRAM_RUBIKA] The Rubika webhook must be absent while off."""
    from config.feature_flags import FEATURE_FLAGS

    if FEATURE_FLAGS["TELEGRAM_RUBIKA"]:
        assert reverse("bridge-webhook-rubika")
    else:
        with pytest.raises(Resolver404):
            resolve("/api/v1/bridge/webhooks/rubika/")


def test_installed_apps() -> None:
    """Both local apps and DRF must be installed."""
    from django.conf import settings

    assert "apps.accounts" in settings.INSTALLED_APPS
    assert "apps.bridge" in settings.INSTALLED_APPS
    assert "rest_framework" in settings.INSTALLED_APPS


def test_jwt_app_removed_when_flag_off() -> None:
    """[DISABLED:JWT_API] simplejwt must not be installed while the flag is off."""
    from django.conf import settings

    from config.feature_flags import FEATURE_FLAGS

    if FEATURE_FLAGS["JWT_API"]:
        assert "rest_framework_simplejwt" in settings.INSTALLED_APPS
    else:
        assert "rest_framework_simplejwt" not in settings.INSTALLED_APPS


def test_celery_runs_eager_when_async_disabled() -> None:
    """[DISABLED:ASYNC_TASKS] tasks must run in-process without Redis."""
    from django.conf import settings

    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["ASYNC_TASKS"]:
        assert settings.CELERY_TASK_ALWAYS_EAGER is True


def test_database_is_sqlite_under_tests() -> None:
    """Tests must never touch MySQL."""
    from django.conf import settings

    assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"

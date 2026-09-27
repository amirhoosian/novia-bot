"""Smoke tests: project boots, URLs resolve, settings load."""

from django.urls import resolve, reverse


def test_root_urlconf_loads() -> None:
    """The admin and API prefixes must be wired in the root URLconf."""
    assert resolve("/admin/").url_name == "index"
    assert reverse("accounts-login") == "/api/v1/accounts/login/"
    assert reverse("bridge-webhook-bale") == "/api/v1/bridge/webhooks/bale/"


def test_bridge_urls_resolve() -> None:
    """Bridge relay/list endpoints must resolve to DRF views."""
    assert resolve("/api/v1/bridge/relay-file/").url_name == "bridge-relay-file"
    assert resolve("/api/v1/bridge/transfers/").url_name == "bridge-transfers-list"


def test_installed_apps() -> None:
    """Both local apps and DRF must be installed."""
    from django.conf import settings

    assert "apps.accounts" in settings.INSTALLED_APPS
    assert "apps.bridge" in settings.INSTALLED_APPS
    assert "rest_framework" in settings.INSTALLED_APPS


def test_database_is_sqlite_under_tests() -> None:
    """Tests must never touch MySQL."""
    from django.conf import settings

    assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"

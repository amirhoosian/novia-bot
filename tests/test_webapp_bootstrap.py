"""WebApp bootstrap: loading-state transitions, auth and role resolution.

The SPA must never hang on the "در حال بارگذاری…" skeleton: a failed
``/state/`` call has to surface a recoverable error (wired in the frontend
below), while the server independently enforces Telegram ``initData``
signatures and resolves the caller's authoritative role. These tests pin the
bootstrap contract at both boundaries — the rendered JS wiring and the JSON
endpoints the JS depends on.
"""

from __future__ import annotations

import pytest
from django.template.loader import render_to_string
from django.test import Client

from apps.users.models import UserProfile
from tests.test_webapp_and_userinfo import make_init_data

pytestmark = pytest.mark.django_db

TOKEN = "123456:TEST-TOKEN"
OWNER = "1008962574"
PLATFORM = "telegram"
STATE = "/api/v1/webapp/state/"
PERMISSIONS = "/api/v1/webapp/admin/permissions/"


@pytest.fixture
def env(monkeypatch):
    """Pin platform, owner id and bot token for signed requests."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    from apps.adminpanel.services import AdminService

    AdminService.ensure_main_admin(PLATFORM)


@pytest.fixture
def client():
    """A Django test client."""
    return Client()


def _js() -> str:
    """Render the WebApp JavaScript template."""
    return render_to_string("bridge/webapp_js.html")


# --- frontend loading-state wiring ----------------------------------------


def test_bootstrap_has_a_deadline_and_catches_failure() -> None:
    """The state call is bounded and ``boot()`` handles rejection."""
    js = _js()
    assert "timeout: 15000" in js
    assert ".catch(function () { showBootError(ERR_BOOT); })" in js
    # A non-ok response must resolve to ``false`` (not leave the spinner up).
    assert "if (!res.ok || !res.data.ok) { return false; }" in js


def test_bootstrap_failure_renders_a_recoverable_error() -> None:
    """A failure paints an error card with a retry button, not the skeleton."""
    js = _js()
    assert "function showBootError(message)" in js
    assert "data-retry" in js
    # The retry button re-enters boot() so a transient failure is recoverable.
    assert 'if (target.hasAttribute("data-retry")) { boot(); return; }' in js
    # The loading header text is replaced on error.
    assert "خطا در بارگذاری" in js


def test_bootstrap_success_clears_the_error_state_and_paints() -> None:
    """On success the header is painted and the error flag reset."""
    js = _js()
    assert "S.bootError = null;" in js
    assert "paintHeader();" in js


# --- server-side bootstrap contract ---------------------------------------


def test_state_rejects_a_tampered_signature(client, env) -> None:
    """A bad ``initData`` answers 403 so the SPA shows its error path."""
    response = client.post(
        STATE,
        data={"init_data": make_init_data(555, tamper=True)},
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json()["ok"] is False


def test_state_accepts_a_valid_signature_and_returns_role(client, env) -> None:
    """A valid ``initData`` bootstraps dashboard + role for an ordinary user."""
    response = client.post(
        STATE,
        data={"init_data": make_init_data(555)},
        content_type="application/json",
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["dashboard"]["user"]["user_id"] == "555"
    assert payload["dashboard"]["role"]["role"] == "free"
    assert payload["dashboard"]["role"]["is_staff"] is False


def test_state_resolves_the_owner_as_staff(client, env) -> None:
    """The configured admin id resolves to ``owner`` with ``is_staff`` true."""
    response = client.post(
        STATE,
        data={"init_data": make_init_data(int(OWNER))},
        content_type="application/json",
    )
    role = response.json()["dashboard"]["role"]
    assert role["role"] == "owner"
    assert role["is_staff"] is True


# --- admin role resolution at the permissions endpoint --------------------


def test_permissions_endpoint_reports_owner(client, env) -> None:
    """The owner is recognized with full permissions, not the free fallback."""
    response = client.get(PERMISSIONS, HTTP_X_INIT_DATA=make_init_data(int(OWNER)))
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["role"] == "owner"
    assert body["is_owner"] is True
    assert "users.manage" in body["permissions"]


def test_ordinary_user_is_not_staff_and_cannot_use_admin_api(client, env) -> None:
    """A free user is refused the admin surface server-side.

    The permissions endpoint answers 403 for non-staff, and the frontend maps
    any non-ok response to the ``free`` fallback snapshot, so an ordinary user
    neither sees the admin tabs nor can call the admin mutations.
    """
    UserProfile.objects.create(platform=PLATFORM, user_id="777", role="free")

    # Server-side: the admin API is closed to a non-staff caller.
    perms = client.get(PERMISSIONS, HTTP_X_INIT_DATA=make_init_data(777))
    assert perms.status_code == 403
    assert perms.json()["ok"] is False

    wallet = client.post(
        "/api/v1/webapp/admin/wallet/",
        data={"user_id": "777", "amount": 1, "reason": "x"},
        content_type="application/json",
        HTTP_X_INIT_DATA=make_init_data(777),
    )
    assert wallet.status_code == 403

    # Frontend-side: a non-ok permissions response is mapped to the free role.
    js = _js()
    assert 'S.adminPerms = { role: "free", is_owner: false, permissions: [], loaded: true };' in js

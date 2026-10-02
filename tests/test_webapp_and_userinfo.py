"""Tests for the Mini App verification API and the admin user-info commands."""

import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest
from django.test import Client

from apps.users.models import UserProfile

pytestmark = pytest.mark.django_db

TOKEN = "123456:TEST-TOKEN"
ADMIN = "1008962574"


def make_init_data(user_id: int, token: str = TOKEN, tamper: bool = False) -> str:
    """Build a valid ``initData`` string signed with ``token``.

    Args:
        user_id: The Telegram user id to embed.
        token: Bot token used as the HMAC key.
        tamper: When true, corrupt the signature after computing it.

    Returns:
        The url-encoded ``initData`` query string.
    """
    fields = {
        "query_id": "AAH_test",
        "user": json.dumps({"id": user_id, "first_name": "Sara", "username": "sara"}),
        "auth_date": "1700000000",
    }
    # Telegram signs the decoded values and url-encodes them afterwards.
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    signature = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if tamper:
        signature = "0" * 64
    return f"{urlencode(fields)}&hash={signature}"


@pytest.fixture
def admin_env(monkeypatch):
    """Pin the Telegram main admin and the WebApp base URL."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", ADMIN)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("WEBAPP_BASE_URL", "https://198-105-112-24.nip.io")
    return ADMIN


@pytest.fixture
def client():
    """A Django test client."""
    return Client()


# --- initData validation -------------------------------------------------


def test_verify_accepts_valid_init_data(client, admin_env):
    """A correctly signed initData is accepted and returns the user facts."""
    resp = client.post(
        "/api/v1/webapp/verify/",
        data=json.dumps({"init_data": make_init_data(555)}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["user"]["user_id"] == "555"


def test_verify_rejects_tampered_signature(client, admin_env):
    """A broken hash is rejected with 403."""
    resp = client.post(
        "/api/v1/webapp/verify/",
        data=json.dumps({"init_data": make_init_data(555, tamper=True)}),
        content_type="application/json",
    )
    assert resp.status_code == 403
    assert resp.json()["ok"] is False


def test_verify_rejects_empty_init_data(client, admin_env):
    """Missing initData is rejected with 403."""
    resp = client.post(
        "/api/v1/webapp/verify/",
        data=json.dumps({"init_data": ""}),
        content_type="application/json",
    )
    assert resp.status_code == 403


def test_verify_rejects_signature_from_other_token(client, admin_env):
    """initData signed with the wrong token is rejected."""
    resp = client.post(
        "/api/v1/webapp/verify/",
        data=json.dumps({"init_data": make_init_data(555, token="999:OTHER")}),
        content_type="application/json",
    )
    assert resp.status_code == 403


def test_webapp_page_serves_html(client, admin_env):
    """The Mini App page loads the Telegram web-app script."""
    resp = client.get("/webapp/")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "telegram-web-app.js" in body
    assert "198-105-112-24" not in body  # origin comes from the server, not the page


def test_webapp_returns_html_not_json(client, admin_env):
    """Regression: DRF used to JSON-quote the whole document.

    ``Response(html_string)`` runs through ``JSONRenderer`` (or the Browsable
    API), so the browser received ``"<!doctype html>…"`` instead of a page.
    """
    resp = client.get("/webapp/")
    assert resp.status_code == 200
    assert "text/html" in resp["Content-Type"]
    assert not resp["Content-Type"].startswith("application/json")
    body = resp.content
    assert body.startswith(b"<!doctype html>")
    assert b"telegram-web-app.js" in body
    # The document itself, not a JSON-escaped copy of it.
    assert not body.startswith(b'"')
    assert b'"<!doctype html>' not in body
    assert b'\n<html lang="fa" dir="rtl">' in body
    # The page still boots Telegram's WebApp and still takes its identity from
    # Telegram: ``TG`` is the ``window.Telegram.WebApp`` handle (with a browser
    # fallback stub), and every API call carries the signed initData.
    assert b"TG.ready();" in body
    assert b"TG.expand();" in body
    assert b"TG.initData" in body
    assert b'"X-Init-Data"' in body
    assert b"/api/v1/webapp/" in body
    # The Mini App page is HTML; the verification API stays JSON.
    api = client.post(
        "/api/v1/webapp/verify/",
        data=json.dumps({"init_data": ""}),
        content_type="application/json",
    )
    assert api.status_code == 403
    assert "application/json" in api["Content-Type"]


# --- admin commands ------------------------------------------------------


class FakeHandler:
    """Records what a command handler sends."""

    def __init__(self):
        self.platform_name = "telegram"
        self.connector = None
        self.messages = []
        self.screens = []

    def send_message(self, chat_id, text):
        self.messages.append(text)

    def send_screen(self, chat_id, text, screen=None, markup=None):
        self.screens.append({"text": text, "screen": screen, "markup": markup})

    @property
    def last(self):
        return self.messages[-1] if self.messages else ""


def _as_main_admin(user_id, monkeypatch):
    """Grant the main-admin role to ``user_id``."""
    from apps.adminpanel.services import AdminService

    AdminService.ensure_main_admin(platform="telegram")


def test_admin_user_info_shows_profile_fields(admin_env, monkeypatch):
    """/admin_user_info renders name, subscription and balances."""
    from apps.adminpanel.userinfo import handle_admin_user_info

    _as_main_admin(ADMIN, monkeypatch)
    UserProfile.objects.create(
        platform="telegram", user_id="777", username="ali", first_name="علی", last_name="رضا"
    )
    h = FakeHandler()
    handle_admin_user_info(h, "1", ADMIN, "/admin_user_info 777")
    text = h.last
    assert "777" in text
    assert "@ali" in text
    assert "موجودی" in text
    assert "پیام‌ها" in text


def test_admin_user_info_accepts_username(admin_env, monkeypatch):
    """A user can be looked up by @username as well as by id."""
    from apps.adminpanel.userinfo import handle_admin_user_info

    _as_main_admin(ADMIN, monkeypatch)
    UserProfile.objects.create(platform="telegram", user_id="888", username="sara")
    h = FakeHandler()
    handle_admin_user_info(h, "1", ADMIN, "/admin_user_info @sara")
    assert "888" in h.last


def test_admin_user_info_reports_unknown_user(admin_env, monkeypatch):
    """An unknown id produces a clear Persian 'not found' message."""
    from apps.adminpanel.userinfo import handle_admin_user_info

    _as_main_admin(ADMIN, monkeypatch)
    h = FakeHandler()
    handle_admin_user_info(h, "1", ADMIN, "/admin_user_info 424242")
    assert "پیدا نشد" in h.last


def test_admin_user_info_denied_for_non_admin(admin_env):
    """A non-admin cannot read user info."""
    from apps.adminpanel.userinfo import handle_admin_user_info

    h = FakeHandler()
    handle_admin_user_info(h, "1", "555000", "/admin_user_info 777")
    assert "⛔️" in h.last


def test_admin_stats_aggregates(admin_env, monkeypatch):
    """/admin_stats counts profiles and totals revenue."""
    from apps.adminpanel.userinfo import handle_admin_stats
    from apps.payments.models import PaymentRequest, PaymentRequestStatus
    from apps.subscriptions.models import Plan

    _as_main_admin(ADMIN, monkeypatch)
    UserProfile.objects.create(platform="telegram", user_id="1", username="a")
    UserProfile.objects.create(platform="telegram", user_id="2", username="b")
    plan = Plan.objects.create(title="پایه", price=1000, duration_days=30)
    PaymentRequest.objects.create(
        user_id="1",
        plan=plan,
        amount=5000,
        status=PaymentRequestStatus.APPROVED,
    )
    h = FakeHandler()
    handle_admin_stats(h, "1", ADMIN, "/admin_stats")
    text = h.last
    assert "کل کاربران" in text
    assert "2" in text
    assert "5,000" in text  # revenue in thousands separators


def test_admin_user_list_paginates(admin_env, monkeypatch):
    """Page 2 shows different users than page 1."""
    from apps.adminpanel.userinfo import handle_admin_user_list

    _as_main_admin(ADMIN, monkeypatch)
    for i in range(25):
        UserProfile.objects.create(platform="telegram", user_id=str(100 + i), username=f"u{i}")

    h1 = FakeHandler()
    handle_admin_user_list(h1, "1", ADMIN, "/admin_user_list")
    first = h1.screens[-1]["text"] if h1.screens else h1.last
    assert "صفحه 1 از 3" in first

    h2 = FakeHandler()
    handle_admin_user_list(h2, "1", ADMIN, "/admin_user_list 2")
    second = h2.screens[-1]["text"] if h2.screens else h2.last
    assert "صفحه 2 از 3" in second
    assert first != second


def test_admin_search_finds_user(admin_env, monkeypatch):
    """/admin_search matches on username and on name."""
    from apps.adminpanel.userinfo import handle_admin_search

    _as_main_admin(ADMIN, monkeypatch)
    UserProfile.objects.create(platform="telegram", user_id="9", username="sara", first_name="سارا")

    h = FakeHandler()
    handle_admin_search(h, "1", ADMIN, "/admin_search sara")
    assert "9" in h.last


def test_admin_search_reports_no_match(admin_env, monkeypatch):
    """A query with no hits says so instead of showing an empty list."""
    from apps.adminpanel.userinfo import handle_admin_search

    _as_main_admin(ADMIN, monkeypatch)
    h = FakeHandler()
    handle_admin_search(h, "1", ADMIN, "/admin_search nosuchperson")
    assert "یافت نشد" in h.last


# --- /setup_webapp -------------------------------------------------------


def test_setup_webapp_sets_menu_button(admin_env):
    """/setup_webapp calls setChatMenuButton with the nip.io URL."""
    from apps.adminpanel.userinfo import handle_setup_webapp

    class FakeConnector:
        def __init__(self):
            self.calls = []

        def set_chat_menu_button(self, url, text="🚀 Mini App", chat_id=None):
            self.calls.append((url, text))
            return {"ok": True}

    h = FakeHandler()
    h.connector = FakeConnector()
    handle_setup_webapp(h, "1", ADMIN, "/setup_webapp")

    assert h.connector.calls == [("https://198-105-112-24.nip.io/webapp/", "🚀 Mini App")]
    assert "ثبت شد" in h.last


def test_setup_webapp_denied_for_non_admin(admin_env):
    """Only the main admin may publish the menu button."""
    from apps.adminpanel.userinfo import handle_setup_webapp

    h = FakeHandler()
    handle_setup_webapp(h, "1", "123", "/setup_webapp")
    assert "⛔️" in h.last
    assert h.connector is None  # never touched the API

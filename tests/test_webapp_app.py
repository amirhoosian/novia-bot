"""Tests for the Mini App: free file access, size gates, JSON API and UI shell.

The WebApp is the one surface where the *browser* is untrusted, so most of
these tests assert that the server refuses what the UI merely warns about.
"""

import hashlib
import hmac
import json
from urllib.parse import urlencode

import pytest
from django.test import Client

from apps.core.roles import (
    FREE_FILE_LIMIT_BYTES,
    HARD_FILE_LIMIT_BYTES,
    RoleError,
    RoleService,
    badge_for,
    max_file_bytes,
)
from apps.users.models import UserProfile, UserRole

pytestmark = pytest.mark.django_db

TOKEN = "123456:TEST-TOKEN"
OWNER = "1008962574"
PLATFORM = "telegram"


def make_init_data(user_id: int, token: str = TOKEN) -> str:
    """Build a valid ``initData`` string signed with ``token``.

    Args:
        user_id: The Telegram user id to embed.
        token: Bot token used as the HMAC key.

    Returns:
        The url-encoded ``initData`` query string.
    """
    fields = {
        "user": json.dumps({"id": user_id, "first_name": "Sara", "username": "sara"}),
        "auth_date": "1700000000",
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return (
        f"{urlencode(fields)}&hash={hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()}"
    )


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


def seed_plans() -> None:
    """Create the default plans, including the free one.

    ``SubscriptionService.grant_free`` needs a ``free`` plan to exist, so any
    test that grants a subscription seeds it first — the same way
    ``test_payments_subscription`` does. (It is deliberately *not* an autouse
    conftest fixture: ``test_seed_default_plans`` asserts the exact number of
    rows created, and a global seed would make it fail.)
    """
    from apps.subscriptions.services import SubscriptionService

    SubscriptionService.seed_default_plans()


def big_text(size: int) -> bytes:
    """A valid UTF-8 text payload of at least ``size`` bytes.

    Used for the size-gate tests: the gate runs *before* any parsing, so an
    oversized payload is enough to prove the rule — and unlike a padded PDF
    (which breaks ``startxref``) or a 5 MB noise image (11 s to build) it is
    instant and always valid.
    """
    block = "سلام دنیا\n".encode()
    repeats = -(-size // len(block))
    return block * repeats


def pdf_bytes(size: int = 512) -> bytes:
    """A *valid* PDF, padded with a legal comment to reach ``size`` bytes.

    The size gate runs before parsing, but a premium user's file really is
    processed — so the fixture has to survive pypdf, not merely be big.
    """
    from apps.files.services import text_to_pdf

    base = text_to_pdf("سلام دنیا")
    if size <= len(base):
        return base
    padding = b"%" + b"x" * (size - len(base) - 8) + b"\n"
    cut = base.rfind(b"%%EOF")
    return base[:cut] + padding + base[cut:]


# --- roles ---------------------------------------------------------------


class TestRoles:
    """The free → premium → admin → owner ladder."""

    def test_default_role_is_free(self):
        UserProfile.objects.create(platform=PLATFORM, user_id="5")
        assert RoleService.resolve(user_id="5", platform=PLATFORM) == UserRole.FREE

    def test_main_admin_is_owner_without_a_profile(self, env):
        assert RoleService.resolve(user_id=OWNER, platform=PLATFORM) == UserRole.OWNER

    def test_subscription_escalates_to_premium(self, env):
        from apps.subscriptions.services import SubscriptionService

        seed_plans()
        SubscriptionService.grant_free(user_id="7", platform=PLATFORM, days=30)
        assert RoleService.resolve(user_id="7", platform=PLATFORM) == UserRole.PREMIUM

    def test_admin_panel_record_escalates_to_admin(self, env):
        from apps.adminpanel.services import AdminService

        AdminService.ensure_main_admin(platform=PLATFORM)
        AdminService.add_sub_admin(user_id="8", added_by=OWNER, platform=PLATFORM)
        assert RoleService.resolve(user_id="8", platform=PLATFORM) == UserRole.ADMIN

    def test_owner_beats_a_stored_premium_role(self, env):
        UserProfile.objects.create(platform=PLATFORM, user_id=OWNER, role=UserRole.PREMIUM)
        assert RoleService.resolve(user_id=OWNER, platform=PLATFORM) == UserRole.OWNER

    def test_badge_labels_match_the_spec(self):
        assert badge_for(UserRole.OWNER) == "👑 مدیر اصلی"
        assert badge_for(UserRole.ADMIN) == "🛡️ ادمین"
        assert badge_for(UserRole.PREMIUM) == "⚡ کاربر ویژه"
        assert badge_for(UserRole.FREE) == "👤 کاربر عادی"

    def test_limits_follow_the_role(self):
        assert max_file_bytes(UserRole.FREE) == FREE_FILE_LIMIT_BYTES
        for role in (UserRole.PREMIUM, UserRole.ADMIN, UserRole.OWNER):
            assert max_file_bytes(role) == HARD_FILE_LIMIT_BYTES

    def test_staff_flag(self, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="9")
        assert RoleService.is_staff(user_id="9", platform=PLATFORM) is False
        assert RoleService.is_staff(user_id=OWNER, platform=PLATFORM) is True

    def test_set_role_persists_and_reads_back(self, env):
        facts = RoleService.set_role(user_id="42", platform=PLATFORM, role=UserRole.PREMIUM)
        assert facts.role == UserRole.PREMIUM
        assert UserProfile.objects.get(user_id="42", platform=PLATFORM).role == UserRole.PREMIUM

    def test_set_role_rejects_an_unknown_role(self, env):
        with pytest.raises(RoleError):
            RoleService.set_role(user_id="42", platform=PLATFORM, role="superuser")

    def test_set_role_refuses_to_demote_the_owner(self, env):
        with pytest.raises(RoleError):
            RoleService.set_role(user_id=OWNER, platform=PLATFORM, role=UserRole.FREE)


class TestSizeGate:
    """The server-side 10 MiB basic-file rule."""

    def test_ordinary_user_may_convert_ten_megabytes(self, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="5")
        facts = RoleService.check_size(user_id="5", platform=PLATFORM, size=FREE_FILE_LIMIT_BYTES)
        assert facts.role == UserRole.FREE

    def test_free_user_is_blocked_above_the_limit_without_upgrade_prompt(self, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="5")
        with pytest.raises(RoleError) as excinfo:
            RoleService.check_size(user_id="5", platform=PLATFORM, size=FREE_FILE_LIMIT_BYTES + 1)
        assert "۱۰ مگابایت" in str(excinfo.value)
        assert "Maximum allowed file size" in str(excinfo.value)
        assert "اشتراک ویژه" not in str(excinfo.value)

    def test_premium_user_is_unlimited(self, env):
        from apps.subscriptions.services import SubscriptionService

        seed_plans()
        SubscriptionService.grant_free(user_id="6", platform=PLATFORM, days=30)
        facts = RoleService.check_size(
            user_id="6", platform=PLATFORM, size=HARD_FILE_LIMIT_BYTES - 1
        )
        assert facts.unlimited is True

    def test_empty_upload_is_rejected(self, env):
        with pytest.raises(RoleError):
            RoleService.check_size(user_id="6", platform=PLATFORM, size=0)


# --- API -----------------------------------------------------------------


class TestStateAPI:
    """``GET /api/v1/webapp/state/`` — one call, everything the SPA needs."""

    def test_state_requires_a_valid_signature(self, client, env):
        response = client.get("/api/v1/webapp/state/", {"init_data": "user=%7B%7D&hash=bogus"})
        assert response.status_code == 403

    def test_state_returns_dashboard_wallet_and_tools(self, client, env):
        response = client.get("/api/v1/webapp/state/", {"init_data": make_init_data(555)})
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["dashboard"]["user"]["user_id"] == "555"
        assert payload["dashboard"]["role"]["badge"] == "👤 کاربر عادی"
        assert payload["dashboard"]["role"]["max_file_bytes"] == FREE_FILE_LIMIT_BYTES
        assert "balance" in payload["wallet"]
        assert {"compress", "extract", "ocr"} <= {t["action"] for t in payload["tools"]}

    def test_state_reports_the_owner_badge(self, client, env):
        response = client.get("/api/v1/webapp/state/", {"init_data": make_init_data(int(OWNER))})
        assert response.json()["dashboard"]["role"]["badge"] == "👑 مدیر اصلی"


class TestConvertAPI:
    """``POST /api/v1/webapp/tools/convert/`` — the offline tool pipeline."""

    def test_convert_requires_a_signature(self, client, env):
        response = client.post(
            "/api/v1/webapp/tools/convert/", {"action": "extract"}, format="multipart"
        )
        assert response.status_code == 403

    def test_convert_runs_a_tool_and_returns_text(self, client, env):
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {
                "init_data": make_init_data(555),
                "action": "extract",
                "file": _upload(pdf_bytes()),
            },
            format="multipart",
        )
        assert response.status_code == 200
        assert response.json()["ok"] is True

    def test_binary_result_is_delivered_to_the_users_telegram_pm(self, client, env, monkeypatch):
        from unittest.mock import patch

        from apps.platforms.base import PlatformFile
        from config.feature_flags import FEATURE_FLAGS

        sent = []

        class _Stub:
            def upload_file(self, file, target_chat_ref, caption=""):
                sent.append((file, target_chat_ref, caption))
                return {"ok": True}

        monkeypatch.setitem(FEATURE_FLAGS, "FILE_PV_DELIVERY", True)
        with patch("apps.platforms.registry.get_connector", return_value=_Stub()):
            response = client.post(
                "/api/v1/webapp/tools/convert/",
                {
                    "init_data": make_init_data(555),
                    "action": "img2pdf",
                    "file": _upload(_png(), "pic.png", "image/png"),
                },
                format="multipart",
            )
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["delivered"] is True
        assert payload["text"] == "فایل پردازش‌شده به پی‌وی تلگرام شما ارسال شد 📥"
        assert not response.has_header("Content-Disposition")
        file, chat_id, caption = sent[0]
        assert isinstance(file, PlatformFile)
        assert chat_id == "555"
        assert file.content.startswith(b"%PDF")
        assert file.filename.endswith(".pdf")
        assert isinstance(caption, str)

    def test_flag_off_falls_back_to_the_http_attachment(self, client, env, monkeypatch):
        from config.feature_flags import FEATURE_FLAGS

        monkeypatch.setitem(FEATURE_FLAGS, "FILE_PV_DELIVERY", False)
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {
                "init_data": make_init_data(555),
                "action": "img2pdf",
                "file": _upload(_png(), "pic.png", "image/png"),
            },
            format="multipart",
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert response.content.startswith(b"%PDF")
        assert "attachment" in response["Content-Disposition"]

    def test_a_failed_pm_delivery_is_a_clean_502(self, client, env):
        from unittest.mock import patch

        class _Boom:
            def upload_file(self, file, target_chat_ref, caption=""):
                raise RuntimeError("telegram down")

        with patch("apps.platforms.registry.get_connector", return_value=_Boom()):
            response = client.post(
                "/api/v1/webapp/tools/convert/",
                {
                    "init_data": make_init_data(555),
                    "action": "img2pdf",
                    "file": _upload(_png(), "pic.png", "image/png"),
                },
                format="multipart",
            )
        assert response.status_code == 502
        body = response.json()
        assert body["ok"] is False
        assert "پی‌وی تلگرام" in body["error"]

    def test_free_user_cannot_upload_over_ten_megabytes(self, client, env):
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {
                "init_data": make_init_data(555),
                "action": "trim",
                "file": _upload(big_text(FREE_FILE_LIMIT_BYTES + 1024), "big.txt", "text/plain"),
            },
            format="multipart",
        )
        assert response.status_code == 403
        body = response.json()
        assert "۱۰ مگابایت" in body["error"]
        assert body["role"]["role"] == "free"

    def test_premium_user_may_upload_over_basic_limit(self, client, env):
        from apps.subscriptions.services import SubscriptionService

        seed_plans()
        SubscriptionService.grant_free(user_id=555, platform=PLATFORM, days=30)
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {
                "init_data": make_init_data(555),
                "action": "trim",
                "file": _upload(big_text(FREE_FILE_LIMIT_BYTES + 1024), "big.txt", "text/plain"),
            },
            format="multipart",
        )
        assert response.status_code == 200

    def test_unknown_action_is_a_clean_400(self, client, env):
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {
                "init_data": make_init_data(555),
                "action": "teleport",
                "file": _upload(pdf_bytes()),
            },
            format="multipart",
        )
        assert response.status_code == 400
        assert response.json()["ok"] is False

    def test_missing_file_is_a_clean_400(self, client, env):
        response = client.post(
            "/api/v1/webapp/tools/convert/",
            {"init_data": make_init_data(555), "action": "extract"},
            format="multipart",
        )
        assert response.status_code == 400


class TestWalletAndAdminAPI:
    """Wallet and admin endpoints, including their permission checks."""

    def test_wallet_returns_balance_and_plans(self, client, env):
        from apps.subscriptions.models import Plan
        from apps.wallet.services import WalletService

        Plan.objects.create(code="pro", title="حرفه‌ای", price=50000, duration_days=30)
        WalletService.deposit(user_id=555, platform=PLATFORM, amount=12000, description="شارژ")
        response = client.get("/api/v1/webapp/wallet/", {"init_data": make_init_data(555)})
        assert response.status_code == 200
        payload = response.json()
        assert payload["balance"] == 12000
        assert payload["transactions"][0]["label"] == "واریز"
        assert payload["plans"][0]["title"] == "حرفه‌ای"

    def test_admin_overview_is_closed_to_normal_users(self, client, env):
        response = client.get("/api/v1/webapp/admin/overview/", {"init_data": make_init_data(555)})
        assert response.status_code == 403

    def test_admin_overview_lists_kpis_for_the_owner(self, client, env):
        UserProfile.objects.create(platform=PLATFORM, user_id="777", username="ali")
        response = client.get(
            "/api/v1/webapp/admin/overview/", {"init_data": make_init_data(int(OWNER))}
        )
        assert response.status_code == 200
        kpis = response.json()["kpis"]
        assert kpis["total_users"] >= 1
        assert "load" in kpis and "revenue" in kpis

    def test_role_change_requires_staff(self, client, env):
        response = client.post(
            "/api/v1/webapp/admin/role/",
            data=json.dumps({"init_data": make_init_data(555), "user_id": "5", "role": "owner"}),
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_owner_can_promote_a_user(self, client, env):
        response = client.post(
            "/api/v1/webapp/admin/role/",
            data=json.dumps(
                {"init_data": make_init_data(int(OWNER)), "user_id": "5", "role": "premium"}
            ),
            content_type="application/json",
        )
        assert response.status_code == 200
        assert response.json()["role"]["role"] == "premium"
        assert UserProfile.objects.get(user_id="5", platform=PLATFORM).role == UserRole.PREMIUM


class TestWebAppPage:
    """The shell the browser loads."""

    def test_page_is_html_not_json(self, client, env):
        response = client.get("/webapp/")
        assert response.status_code == 200
        assert "text/html" in response["Content-Type"]
        assert response.content.startswith(b"<!doctype html>")

    def test_page_declares_rtl_and_the_dark_palette(self, client, env):
        body = client.get("/webapp/").content.decode()
        assert 'dir="rtl"' in body and 'lang="fa"' in body
        assert "#0B0F17" in body and "#161F30" in body
        assert "#6366F1" in body and "#06B6D4" in body

    def test_page_has_the_five_bottom_nav_items(self, client, env):
        body = client.get("/webapp/").content.decode()
        for route in ("home", "tools", "ai", "wallet", "admin"):
            assert f'data-route="{route}"' in body
        for icon in ("🏠", "🛠", "🤖", "💳", "⚙️"):
            assert icon in body

    def test_page_renders_every_role_badge(self, client, env):
        body = client.get("/webapp/").content.decode()
        for badge in ("👑 مدیر اصلی", "🛡️ ادمین", "⚡ کاربر ویژه", "👤 کاربر عادی"):
            assert badge in body

    def test_page_has_the_size_gate_copy(self, client, env):
        body = client.get("/webapp/").content.decode()
        assert "آماده تبدیل رایگان" in body
        assert "Maximum allowed file size" in body
        assert "دسترسی رایگان به ابزارهای پایه" in body

    def test_page_carries_no_user_data(self, client, env):
        """No identity is baked into the HTML — the SPA fetches it."""
        body = client.get("/webapp/").content.decode()
        assert OWNER not in body

    def test_page_never_leaks_a_template_comment(self, client, env):
        """Django's ``{# … #}`` only strips single-line comments.

        A multi-line one survives rendering and is printed to every visitor,
        so the rendered page must carry no raw comment marker at all.
        """
        body = client.get("/webapp/").content.decode()
        assert "{#" not in body

    def test_page_ships_the_topup_route(self, client, env):
        """The wallet tab must reach the top-up screen (Task 2)."""
        body = client.get("/webapp/").content.decode()
        assert '"#/topup"' in body
        assert "data-recharge" in body


def _upload(data: bytes, name: str = "doc.pdf", mime: str = "application/pdf"):
    """Build an in-memory upload for the multipart client."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(name, data, content_type=mime)


def _png() -> bytes:
    """A tiny valid PNG."""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 20), (90, 60, 200)).save(buffer, format="PNG")
    return buffer.getvalue()

"""The operational Admin panel ``/apanel`` (``apan:`` buttons).

Boundaries under test:

* **render** — ``/apanel`` answers an authorized Admin with exactly the
  sections that Admin may open (plus the universal close row); the keyboard
  is never rendered empty;
* **RBAC** — a caller without a staff identity is refused by ``/apanel``, a
  press on a section outside the caller's permission set is answered with the
  denial alert and renders nothing;
* **navigation** — an authorized press renders the section screen in place;
* **user search** — the user section arms a search prompt, a typed query is
  answered with the matching user buttons, and the prompt survives a typo or a
  reply-keyboard label while it ends as soon as the section is left;
* **premium slice** — the canned premium list renders without raising and shows
  exactly the subscriptions that are active right now (perpetual ones included).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from django.test import Client

from apps.adminpanel import admin_panel
from apps.adminpanel.guards import DENIED
from apps.bridge import keyboards as kb
from apps.users.models import UserProfile
from config.feature_flags import FEATURE_FLAGS
from tests.test_admin_panel_inline import Outbox, button_pairs, markup_pairs
from tests.test_webapp_app import OWNER, PLATFORM, TOKEN

pytestmark = pytest.mark.django_db

WEBHOOK = "/api/v1/bridge/webhooks/telegram/"

SUB_ADMIN = "555001"
NORMAL = "777"

#: The home screen of an Admin holding every permission, in menu order.
FULL_HOME: list[tuple[str, str]] = [
    ("📊 آمار", "apan:stats"),
    ("👥 کاربران", "apan:users"),
    ("🛡 مدیریت ادمین‌ها", "apan:admins"),
    ("💰 مالی", "apan:money"),
    ("📢 پیام همگانی", "apan:broadcast"),
    ("❌ بستن", "apan:close"),
]

#: A statistics + users Admin only earns these rows.
LIMITED_HOME: list[tuple[str, str]] = [
    ("📊 آمار", "apan:stats"),
    ("👥 کاربران", "apan:users"),
    ("❌ بستن", "apan:close"),
]


@pytest.fixture
def env(monkeypatch):
    """Pin the platform, the owner and the bot token for every test."""
    monkeypatch.setenv("ACTIVE_PLATFORM", PLATFORM)
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", OWNER)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    return monkeypatch


@pytest.fixture
def outbox():
    """Never touch the real platform APIs; record the payloads instead."""
    from apps.bridge import commands as bridge_commands

    bridge_commands._COMMAND_HANDLERS.clear()
    box = Outbox()
    with patch("apps.platforms.telegram.TelegramConnector", return_value=box):
        with patch("apps.platforms.registry.get_connector", return_value=box):
            yield box
    bridge_commands._COMMAND_HANDLERS.clear()


@pytest.fixture(autouse=True)
def clean_prompts():
    """The prompt store is process-wide — never leak a pending state."""
    admin_panel.clear_all()
    yield
    admin_panel.clear_all()


@pytest.fixture
def sub_admin(env):
    """An Admin limited to the statistics and the user sections."""
    from apps.adminpanel.models import AdminRole, AdminUser
    from apps.adminpanel.permissions import permission_overrides_for

    return AdminUser.objects.create(
        user_id=SUB_ADMIN,
        platform=PLATFORM,
        role=AdminRole.SUB,
        permissions=["users", "stats"],
        permission_overrides=permission_overrides_for(["users", "stats"]),
        is_active=True,
    ).user_id


def post_webhook(update: dict):
    """POST one raw Telegram update to the webhook."""
    return Client().post(WEBHOOK, data=json.dumps(update), content_type="application/json")


def text_message(text: str, *, user_id: int) -> dict:
    """Build a private-text update."""
    return {
        "update_id": 7,
        "message": {
            "message_id": 3,
            "from": {"id": user_id, "first_name": "Amir", "username": "amirx"},
            "chat": {"id": user_id, "type": "private"},
            "date": 1700000000,
            "text": text,
        },
    }


def callback_update(data: str, *, user_id: int, message_id: int | None = 42, chat_id: int = 77):
    """Build a Telegram ``callback_query`` update."""
    callback: dict = {"id": "cb1", "from": {"id": user_id}, "data": data}
    if message_id is not None:
        callback["message"] = {"message_id": message_id, "chat": {"id": chat_id}}
    return {"update_id": 9, "callback_query": callback}


def open_panel(outbox, *, user_id: int) -> list[tuple[str, str]]:
    """Press ``/apanel`` and return the rendered ``(label, data)`` pairs."""
    response = post_webhook(text_message("/apanel", user_id=user_id))
    assert response.status_code == 200
    assert outbox.inline, "/apanel did not render an inline panel"
    _chat_id, _text, buttons = outbox.inline[-1]
    return button_pairs(buttons)


def press(data: str, *, user_id: int) -> None:
    """Press one ``apan:`` button."""
    post_webhook(callback_update(data, user_id=user_id))


def alerts(outbox) -> list[str]:
    """Every non-empty callback answer text (the denial alerts)."""
    return [text for _cid, text, _alert in outbox.answers if text]


def edits(outbox) -> list[str]:
    """The text of every in-place edit the panel produced."""
    return [text for _chat, _mid, text, _markup in outbox.edits]


def type_text(text: str, *, user_id: int) -> None:
    """Send one plain text message as an answer to an armed prompt."""
    post_webhook(text_message(text, user_id=user_id))


def outbound(outbox) -> list[str]:
    """Every text the bot produced, whatever transport carried it."""
    return (
        [text for _chat, text in outbox.messages]
        + [text for _chat, text, _buttons in outbox.inline]
        + [text for _chat, text, _markup in outbox.markups]
        + [text for _chat, _mid, text, _markup in outbox.edits]
    )


@pytest.fixture
def sara(env):
    """A user the query ``sara`` must find."""
    return UserProfile.objects.create(
        platform=PLATFORM,
        user_id="9001",
        first_name="Sara",
        username="sara_k",
    )


# --- render ------------------------------------------------------------------


def test_the_owner_gets_every_section_button(env, outbox) -> None:
    """The owner's home screen carries all four sections plus close."""
    assert open_panel(outbox, user_id=int(OWNER)) == FULL_HOME


def test_a_limited_admin_only_gets_the_sections_they_may_open(env, outbox, sub_admin) -> None:
    """Sections without the matching permission are not rendered."""
    assert open_panel(outbox, user_id=int(sub_admin)) == LIMITED_HOME


def test_a_regular_user_is_denied_the_panel(env, outbox) -> None:
    """``/apanel`` refuses a caller without a staff identity."""
    response = post_webhook(text_message("/apanel", user_id=int(NORMAL)))
    assert response.status_code == 200

    assert not outbox.inline, "a stranger must not receive the admin panel"
    assert DENIED in [text for _chat, text in outbox.messages]


# --- navigation --------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("apan:stats", "آمار سیستم"),
        ("apan:users", "مدیریت کاربران"),
        ("apan:money", "بخش مالی"),
        ("apan:broadcast", "پیام همگانی"),
    ],
)
def test_an_authorized_press_renders_the_section(env, outbox, data, expected) -> None:
    """Each home button opens its own screen in place."""
    press(data, user_id=int(OWNER))

    assert not alerts(outbox), "an authorized press must not be refused"
    assert edits(outbox), f"{data} did not render anything"
    assert expected in edits(outbox)[-1]


def test_the_back_row_returns_to_the_home_screen(env, outbox) -> None:
    """A section screen ends with the back row pointing home."""
    press("apan:users", user_id=int(OWNER))

    _chat, _mid, _text, markup = outbox.edits[-1]
    assert ("◀️ بازگشت", "apan:home") in markup_pairs(markup)


# --- RBAC --------------------------------------------------------------------


def test_a_press_on_a_forbidden_section_renders_nothing(env, outbox, sub_admin) -> None:
    """A section outside the permission set is refused, never rendered."""
    press("apan:money", user_id=int(sub_admin))

    assert edits(outbox) == [], "a forbidden section must not render"
    assert alerts(outbox) == ["⛔️ دسترسی مالی ندارید."]


def test_a_press_by_a_stranger_is_refused(env, outbox) -> None:
    """A non-staff press is answered with the staff denial only."""
    press("apan:users", user_id=int(NORMAL))

    assert edits(outbox) == []
    assert not outbox.inline
    assert alerts(outbox) == ["⛔️ دسترسی مدیریتی ندارید."]


def test_every_rendered_button_is_routable(env, outbox) -> None:
    """Every home button must be an ``apan:`` token the router knows."""
    rendered = {data for _label, data in open_panel(outbox, user_id=int(OWNER))}

    for data in rendered:
        assert data.startswith(admin_panel.PANEL_PREFIX), data
    assert rendered == {data for _label, data in FULL_HOME}
    assert FEATURE_FLAGS["ADMIN_PANEL"] is True


# --- user search --------------------------------------------------------------


def test_opening_the_user_section_shows_management_keyboard(env, outbox) -> None:
    """The user screen shows canned slices and a search button, no prompt armed yet."""
    press("apan:users", user_id=int(OWNER))

    assert not admin_panel.has_prompt(PLATFORM, OWNER)
    assert edits(outbox), "the user screen did not render"
    _chat, _mid, text, markup = outbox.edits[-1]
    assert "👥 <b>مدیریت کاربران</b>" in text
    pairs = markup_pairs(markup)
    assert ("🆕 آخرین کاربران", "apan:users:recent") in pairs
    assert ("⭐ اشتراک‌داران", "apan:users:premium") in pairs
    assert ("🚫 مسدودان", "apan:users:banned") in pairs
    assert ("🔍 جستجو", "apan:users:search") in pairs


def test_a_typed_query_is_answered_with_the_matching_users(env, outbox, sara) -> None:
    """A query returns the matching user buttons and keeps the box open."""
    press("apan:users", user_id=int(OWNER))
    press("apan:users:search", user_id=int(OWNER))
    type_text("sara", user_id=int(OWNER))

    assert outbox.inline, "a query must be answered with a result list"
    _chat, text, buttons = outbox.inline[-1]
    assert "🔍 نتایج «sara»" in text
    assert ("👤 Sara", "apan:u:9001") in button_pairs(buttons)
    assert admin_panel.has_prompt(PLATFORM, OWNER), "the search box must stay open"


def test_a_search_result_opens_the_user_screen(env, outbox, sara) -> None:
    """A result button renders the management screen of that user."""
    press("apan:u:9001", user_id=int(OWNER))

    assert edits(outbox), "the user screen did not render"
    assert "اطلاعات کاربر" in edits(outbox)[-1]
    pairs = markup_pairs(outbox.edits[-1][3])
    assert ("✉️ ارسال پیام", "apan:u:9001:msg") in pairs
    assert ("💰 تغییر موجودی", "apan:u:9001:bal") in pairs


def test_a_query_without_a_match_says_so(env, outbox) -> None:
    """An unmatched query is answered with the empty result screen."""
    press("apan:users", user_id=int(OWNER))
    press("apan:users:search", user_id=int(OWNER))
    type_text("zzz-no-such-user", user_id=int(OWNER))

    _chat, text, buttons = outbox.inline[-1]
    assert "نتیجه‌ای پیدا نشد." in text
    assert ("◀️ بازگشت", "apan:home") in button_pairs(buttons)
    assert button_pairs(buttons) == [("◀️ بازگشت", "apan:home")], "a lone back row, no duplicates"


def test_an_empty_answer_is_rejected_and_keeps_the_search_prompt(env, outbox) -> None:
    """A whitespace answer must not cancel the search."""
    press("apan:users", user_id=int(OWNER))
    press("apan:users:search", user_id=int(OWNER))
    type_text("   ", user_id=int(OWNER))

    assert "❌ متن خالی است." in [text for _chat, text in outbox.messages]
    assert admin_panel.has_prompt(PLATFORM, OWNER)


def test_a_reply_keyboard_label_is_navigation_not_a_query(env, outbox) -> None:
    """Pressing a menu label must reach the menu, never the search box."""
    press("apan:users", user_id=int(OWNER))
    press("apan:users:search", user_id=int(OWNER))
    inline_before = len(outbox.inline)

    type_text(kb.ADMIN_PANEL_LABEL, user_id=int(OWNER))

    assert admin_panel.has_prompt(PLATFORM, OWNER), "a label must not cancel the search"
    assert len(outbox.inline) == inline_before + 1, "the label must reach the menu handlers"
    assert not any("نتایج" in text for text in outbound(outbox))


def test_a_search_after_the_permission_was_revoked_is_refused(env, outbox, sub_admin) -> None:
    """The ``users.view`` check runs on the query, not only on the screen."""
    from apps.adminpanel.services import AdminService

    press("apan:users", user_id=int(sub_admin))
    press("apan:users:search", user_id=int(sub_admin))
    assert admin_panel.has_prompt(PLATFORM, sub_admin)

    AdminService.set_permissions(user_id=sub_admin, permissions=["stats"], platform=PLATFORM)

    type_text("sara", user_id=int(sub_admin))

    assert "⛔️ دسترسی کاربران ندارید." in [text for _chat, text in outbox.messages]
    assert not any("نتایج" in text for text in outbound(outbox))


def test_leaving_the_user_section_ends_the_search_prompt(env, outbox) -> None:
    """The prompt belongs to the user section only."""
    press("apan:users", user_id=int(OWNER))
    press("apan:users:search", user_id=int(OWNER))
    assert admin_panel.has_prompt(PLATFORM, OWNER)

    press("apan:home", user_id=int(OWNER))

    assert not admin_panel.has_prompt(PLATFORM, OWNER)


def test_a_query_after_leaving_the_section_is_not_swallowed(env, outbox) -> None:
    """Outside the user section a typed message reaches the normal handlers."""
    press("apan:users", user_id=int(OWNER))
    press("apan:home", user_id=int(OWNER))
    inline_before = len(outbox.inline)

    type_text("sara", user_id=int(OWNER))

    assert not admin_panel.has_prompt(PLATFORM, OWNER)
    assert len(outbox.inline) == inline_before, "an unarmed query must not render results"
    assert not any("نتایج" in text for text in outbound(outbox))


# --- premium slice -------------------------------------------------------------


@pytest.fixture
def subscribers(env):
    """Four subscribers: valid, expired, perpetual and switched off."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.subscriptions.models import Subscription
    from apps.users.models import UserProfile

    window = timezone.now()
    cases = [
        ("9101", "Vera", True, window + timedelta(days=30)),
        ("9102", "Gone", True, window - timedelta(days=1)),
        ("9103", "Perp", True, None),
        ("9104", "Off", False, window + timedelta(days=30)),
        # Expiry boundary: a window that ends "now" is already over, exactly
        # like ``Subscription.is_expired`` (``now >= expires_at``).
        ("9106", "Edge", True, window),
    ]
    for user_id, name, is_active, expires_at in cases:
        UserProfile.objects.create(platform=PLATFORM, user_id=user_id, first_name=name)
        Subscription.objects.create(
            platform=PLATFORM,
            user_id=user_id,
            is_active=is_active,
            expires_at=expires_at,
        )
    return {user_id for user_id, _name, _active, _exp in cases}


def test_the_premium_slice_never_crashes_on_the_clock(env, outbox) -> None:
    """Opening the premium slice must not raise (it used to call identity.now())."""
    press("apan:users:premium", user_id=int(OWNER))

    assert not alerts(outbox), "an authorized press must not be refused"
    assert edits(outbox), "the premium slice did not render"


def test_the_premium_slice_lists_only_current_subscribers(env, outbox, subscribers) -> None:
    """Valid and perpetual subscriptions show; expired and disabled ones do not."""
    press("apan:users:premium", user_id=int(OWNER))

    _chat, _mid, text, markup = outbox.edits[-1]
    assert "⭐ اشتراک‌داران" in text
    assert "2 کاربر" in text

    pairs = markup_pairs(markup)
    assert ("👤 Vera", "apan:u:9101") in pairs
    assert ("👤 Perp", "apan:u:9103") in pairs
    assert ("👤 Gone", "apan:u:9102") not in pairs, "an expired subscription is not premium"
    assert ("👤 Off", "apan:u:9104") not in pairs, "a disabled subscription is not premium"
    assert ("👤 Edge", "apan:u:9106") not in pairs, "the expiry boundary counts as expired"


def test_the_premium_slice_is_scoped_to_this_platform(env, outbox, subscribers) -> None:
    """A subscription on another platform never leaks into the slice."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.subscriptions.models import Subscription
    from apps.users.models import UserProfile

    UserProfile.objects.create(platform="bale", user_id="9105", first_name="Bale")
    Subscription.objects.create(
        platform="bale",
        user_id="9105",
        is_active=True,
        expires_at=timezone.now() + timedelta(days=5),
    )

    press("apan:users:premium", user_id=int(OWNER))

    _chat, _mid, text, markup = outbox.edits[-1]
    assert "2 کاربر" in text
    assert ("👤 Bale", "apan:u:9105") not in markup_pairs(markup)


# --- Special AI and File Access Controls ----------------------------------------


def test_user_screen_shows_ai_and_file_status(env, outbox) -> None:
    """The user screen displays Special AI and file access status."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8888",
        first_name="TestUser",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        is_special_ai_enabled=True,
        special_ai_allowance=50000,
        special_ai_expires_at=timezone.now() + timedelta(days=7),
        special_file_expires_at=timezone.now() + timedelta(days=14),
    )

    press("apan:u:8888", user_id=int(OWNER))

    assert edits(outbox), "user screen did not render"
    text = edits(outbox)[-1]
    assert "🤖 AI ویژه: فعال (50,000 توکن)" in text
    assert "انقضا:" in text
    assert "📁 فایل ارتقایی: فعال تا" in text


def test_user_screen_shows_disabled_ai_and_file(env, outbox) -> None:
    """The user screen shows disabled status when entitlements are off."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8889",
        first_name="TestUser2",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        is_special_ai_enabled=False,
        special_ai_allowance=0,
        special_file_expires_at=None,
    )

    press("apan:u:8889", user_id=int(OWNER))

    assert edits(outbox), "user screen did not render"
    text = edits(outbox)[-1]
    assert "🤖 AI ویژه: غیرفعال" in text
    assert "📁 فایل ارتقایی: غیرفعال" in text


def test_ai_enable_flow_requires_allowance_and_reason(env, outbox) -> None:
    """Enabling AI prompts for allowance/expiry then reason."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8890",
        first_name="TestUser3",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        is_special_ai_enabled=False,
    )

    press("apan:u:8890", user_id=int(OWNER))
    press("apan:u:8890:ai", user_id=int(OWNER))

    # Should ask for allowance and expiry
    msgs = [text for _chat, text in outbox.messages]
    assert any("معاونت هوش مصنوعی" in m for m in msgs)

    # Provide invalid allowance
    type_text("invalid", user_id=int(OWNER))
    msgs = [text for _chat, text in outbox.messages]
    assert any("معاونت باید عددی" in m for m in msgs)

    # Provide valid allowance and expiry
    type_text("100000 30", user_id=int(OWNER))
    msgs = [text for _chat, text in outbox.messages]
    assert any("دلیل فعال‌سازی" in m for m in msgs)

    # Provide reason
    type_text("تست AI", user_id=int(OWNER))

    # Should succeed
    msgs = [text for _chat, text in outbox.messages]
    assert any("هوش مصنوعی ویژه فعال شد" in m for m in msgs)

    # Verify in database
    from apps.adminpanel.auth import AdminAuth
    identity = AdminAuth.resolve(user_id="8890", platform=PLATFORM)
    assert identity.is_special_ai_enabled is True
    assert identity.special_ai_allowance == 100000
    assert identity.special_ai_expires_at is not None


def test_ai_disable_flow_requires_reason(env, outbox) -> None:
    """Disabling AI prompts for reason."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8891",
        first_name="TestUser4",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        is_special_ai_enabled=True,
        special_ai_allowance=50000,
        special_ai_expires_at=timezone.now() + timedelta(days=7),
    )

    press("apan:u:8891", user_id=int(OWNER))
    press("apan:u:8891:ai", user_id=int(OWNER))

    # Should ask for reason
    msgs = [text for _chat, text in outbox.messages]
    assert any("دلیل غیرفعال‌سازی" in m for m in msgs)

    # Provide reason
    type_text("تست غیرفعال‌سازی", user_id=int(OWNER))

    # Should succeed
    msgs = [text for _chat, text in outbox.messages]
    assert any("هوش مصنوعی ویژه غیرفعال شد" in m for m in msgs)

    # Verify in database
    from apps.adminpanel.auth import AdminAuth
    identity = AdminAuth.resolve(user_id="8891", platform=PLATFORM)
    assert identity.is_special_ai_enabled is False
    assert identity.special_ai_allowance == 0


def test_file_enable_flow_requires_expiry_and_reason(env, outbox) -> None:
    """Enabling file access prompts for expiry then reason."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8892",
        first_name="TestUser5",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        special_file_expires_at=None,
    )

    press("apan:u:8892", user_id=int(OWNER))
    press("apan:u:8892:file", user_id=int(OWNER))

    # Should ask for expiry
    msgs = [text for _chat, text in outbox.messages]
    assert any("روزهای انقضای دسترسی فایل" in m for m in msgs)

    # Provide valid expiry
    type_text("60", user_id=int(OWNER))
    msgs = [text for _chat, text in outbox.messages]
    assert any("دلیل فعال‌سازی" in m for m in msgs)

    # Provide reason
    type_text("تست فایل", user_id=int(OWNER))

    # Should succeed
    msgs = [text for _chat, text in outbox.messages]
    assert any("دسترسی فایل ارتقایی فعال شد" in m for m in msgs)

    # Verify in database
    from apps.adminpanel.auth import AdminAuth
    identity = AdminAuth.resolve(user_id="8892", platform=PLATFORM)
    assert identity.special_file_expires_at is not None


def test_file_disable_flow_requires_reason(env, outbox) -> None:
    """Disabling file access prompts for reason."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8893",
        first_name="TestUser6",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        special_file_expires_at=timezone.now() + timedelta(days=14),
    )

    press("apan:u:8893", user_id=int(OWNER))
    press("apan:u:8893:file", user_id=int(OWNER))

    # Should ask for reason
    msgs = [text for _chat, text in outbox.messages]
    assert any("دلیل غیرفعال‌سازی" in m for m in msgs)

    # Provide reason
    type_text("تست غیرفعال‌سازی فایل", user_id=int(OWNER))

    # Should succeed
    msgs = [text for _chat, text in outbox.messages]
    assert any("دسترسی فایل ارتقایی غیرفعال شد" in m for m in msgs)

    # Verify in database
    from apps.adminpanel.auth import AdminAuth
    identity = AdminAuth.resolve(user_id="8893", platform=PLATFORM)
    assert identity.special_file_expires_at is None


def test_ai_and_file_controls_require_users_manage_permission(env, outbox, sub_admin) -> None:
    """Sub-admin without users.manage cannot access AI/file controls."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="8894",
        first_name="TestUser7",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
    )

    press("apan:u:8894", user_id=int(sub_admin))
    # The sub_admin fixture has users permission, so this should work
    # Let's test with an admin that has no permissions
    from apps.adminpanel.services import AdminService

    AdminService.set_permissions(user_id=sub_admin, permissions=["stats"], platform=PLATFORM)

    press("apan:u:8894:ai", user_id=int(sub_admin))
    alerts_list = alerts(outbox)
    assert "⛔️ دسترسی مدیریت کاربران ندارید." in alerts_list


# --- prompt state regression tests ---------------------------------------------


def test_prompt_rearmed_after_ai_enable_validation_error(env, outbox) -> None:
    """After a validation error in AI enable flow, prompt must be re-armed."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="99999",
        first_name="TestUser",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        is_special_ai_enabled=False,
    )

    press("apan:u:99999", user_id=int(OWNER))
    press("apan:u:99999:ai", user_id=int(OWNER))

    assert admin_panel.has_prompt(PLATFORM, OWNER)

    # Send invalid allowance
    type_text("invalid", user_id=int(OWNER))

    # Prompt must be re-armed for retry
    assert admin_panel.has_prompt(PLATFORM, OWNER), "Prompt should be re-armed after validation error"
    prompt_key = f"{PLATFORM}:{OWNER}"
    token = admin_panel._get_prompt_token(PLATFORM, OWNER)
    assert token is not None
    assert token.startswith("ai_enable:"), f"Expected ai_enable prompt, got {token}"

    # Send valid allowance
    type_text("100000 30", user_id=int(OWNER))

    # Prompt should now be reason prompt
    assert admin_panel.has_prompt(PLATFORM, OWNER)
    token = admin_panel._get_prompt_token(PLATFORM, OWNER)
    assert token is not None
    assert token.startswith("reason:ai_enable:"), f"Expected reason prompt, got {token}"

    # Send reason
    type_text("تست AI", user_id=int(OWNER))

    # Prompt should be cleared after success
    assert not admin_panel.has_prompt(PLATFORM, OWNER), "Prompt should be cleared after successful completion"


def test_prompt_rearmed_after_file_enable_validation_error(env, outbox) -> None:
    """After a validation error in file enable flow, prompt must be re-armed."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.users.models import UserProfile

    UserProfile.objects.create(
        platform=PLATFORM,
        user_id="99998",
        first_name="TestUser2",
        is_special=True,
        special_expires_at=timezone.now() + timedelta(days=30),
        special_file_expires_at=None,
    )

    press("apan:u:99998", user_id=int(OWNER))
    press("apan:u:99998:file", user_id=int(OWNER))

    assert admin_panel.has_prompt(PLATFORM, OWNER)

    # Send invalid expiry
    type_text("invalid", user_id=int(OWNER))

    # Prompt must be re-armed for retry
    assert admin_panel.has_prompt(PLATFORM, OWNER), "Prompt should be re-armed after validation error"
    prompt_key = f"{PLATFORM}:{OWNER}"
    token = admin_panel._get_prompt_token(PLATFORM, OWNER)
    assert token is not None
    assert token.startswith("file_enable:"), f"Expected file_enable prompt, got {token}"

    # Send valid expiry
    type_text("60", user_id=int(OWNER))

    # Prompt should now be reason prompt
    assert admin_panel.has_prompt(PLATFORM, OWNER)
    token = admin_panel._get_prompt_token(PLATFORM, OWNER)
    assert token is not None
    assert token.startswith("reason:file_enable:"), f"Expected reason prompt, got {token}"

    # Send reason
    type_text("تست فایل", user_id=int(OWNER))

    # Prompt should be cleared after success
    assert not admin_panel.has_prompt(PLATFORM, OWNER), "Prompt should be cleared after successful completion"


# --- Prompt store hardening regression tests -----------------------------------


def test_take_prompt_atomicity_across_processes() -> None:
    """_take_prompt must be atomic: only one process can consume a prompt."""
    import multiprocessing
    import os
    import sys
    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test')
    sys.path.insert(0, '/home/amirdev/Documents/projects/novia-bot')
    django.setup()

    from apps.adminpanel import admin_panel

    def worker_take(user_id, results, worker_id):
        token = admin_panel._take_prompt("telegram", user_id)
        results[f'worker_{worker_id}'] = {
            'token': token,
            'has_prompt': admin_panel.has_prompt("telegram", user_id)
        }

    admin_panel.clear_all()

    user_id = "atomic_test_user"
    admin_panel._arm_prompt("telegram", user_id, "test_token")
    assert admin_panel.has_prompt("telegram", user_id)

    manager = multiprocessing.Manager()
    results = manager.dict()

    processes = []
    for i in range(10):
        p = multiprocessing.Process(target=worker_take, args=(user_id, results, i))
        processes.append(p)

    for p in processes:
        p.start()
    for p in processes:
        p.join()

    successful = 0
    for k, v in results.items():
        if v['token'] is not None:
            successful += 1
            assert v['token'] == "test_token", f"Wrong token from {k}"
            assert v['has_prompt'] is False, f"Prompt should be consumed for {k}"
        else:
            assert v['has_prompt'] is False, f"Prompt should be gone for {k}"

    # Exactly one worker should have succeeded
    assert successful == 1, f"Expected exactly 1 successful take, got {successful}"
    # After all takes, prompt should be gone
    assert not admin_panel.has_prompt("telegram", "atomic_test_user")


def test_prompt_store_rearms_after_validation_error_ai() -> None:
    """After validation error in AI enable flow, prompt is re-armed correctly."""
    import multiprocessing
    import os
    import sys
    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test')
    sys.path.insert(0, '/home/amirdev/Documents/projects/novia-bot')
    django.setup()

    from apps.adminpanel import admin_panel

    admin_panel.clear_all()

    user_id = "validation_ai_test"
    admin_panel._arm_prompt("telegram", user_id, "ai_enable:99999")
    assert admin_panel.has_prompt("telegram", user_id)

    # Simulate validation error: worker takes, validates, fails, re-arms
    token = admin_panel._take_prompt("telegram", user_id)
    assert token == "ai_enable:99999"
    assert not admin_panel.has_prompt("telegram", user_id)

    # Re-arm with reason prompt (simulating validation error recovery)
    admin_panel._arm_prompt("telegram", user_id, "reason:ai_enable:99999:100000:30")
    assert admin_panel.has_prompt("telegram", user_id)

    token = admin_panel._get_prompt_token("telegram", user_id)
    assert token is not None
    assert token.startswith("reason:ai_enable:")

    # Consume the reason prompt
    token = admin_panel._take_prompt("telegram", user_id)
    assert token is not None
    assert token.startswith("reason:ai_enable:")
    assert not admin_panel.has_prompt("telegram", user_id)


def test_prompt_store_rearms_after_validation_error_file() -> None:
    """After validation error in file enable flow, prompt is re-armed correctly."""
    import multiprocessing
    import os
    import sys
    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test')
    sys.path.insert(0, '/home/amirdev/Documents/projects/novia-bot')
    django.setup()

    from apps.adminpanel import admin_panel

    admin_panel.clear_all()

    user_id = "validation_file_test"
    admin_panel._arm_prompt("telegram", user_id, "file_enable:99998")
    assert admin_panel.has_prompt("telegram", user_id)

    # Simulate validation error
    token = admin_panel._take_prompt("telegram", user_id)
    assert token == "file_enable:99998"
    assert not admin_panel.has_prompt("telegram", user_id)

    # Re-arm with reason prompt
    admin_panel._arm_prompt("telegram", user_id, "reason:file_enable:99998:60")
    assert admin_panel.has_prompt("telegram", user_id)

    token = admin_panel._get_prompt_token("telegram", user_id)
    assert token is not None
    assert token.startswith("reason:file_enable:")

    token = admin_panel._take_prompt("telegram", user_id)
    assert token is not None
    assert token.startswith("reason:file_enable:")
    assert not admin_panel.has_prompt("telegram", user_id)


def test_prompt_store_handles_cache_permission_failure_gracefully() -> None:
    """Cache permission errors are logged and handled without crashing."""
    import os
    import shutil
    import sys
    import django

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test')
    sys.path.insert(0, '/home/amirdev/Documents/projects/novia-bot')
    django.setup()

    from apps.adminpanel import admin_panel

    admin_panel.clear_all()

    user_id = "permission_test"
    admin_panel._arm_prompt("telegram", user_id, "test_token")
    assert admin_panel.has_prompt("telegram", user_id)

    # Make cache directory read-only
    cache_dir = admin_panel._PROMPT_CACHE_DIR
    os.chmod(cache_dir, 0o555)

    try:
        # _arm_prompt should raise on permission error
        try:
            admin_panel._arm_prompt("telegram", user_id, "new_token")
            # If it doesn't raise, that's a bug
            assert False, "Expected PermissionError on write to read-only cache"
        except PermissionError:
            pass  # Expected

        # has_prompt should not crash, should return False or True gracefully
        result = admin_panel.has_prompt("telegram", user_id)
        assert isinstance(result, bool), "has_prompt must not raise"

        # _take_prompt should return None gracefully
        token = admin_panel._take_prompt("telegram", user_id)
        assert token is None, "_take_prompt should return None on failure"

    finally:
        os.chmod(cache_dir, 0o755)
        # Re-initialize cache
        admin_panel.clear_all()


def test_prompt_lock_prevents_concurrent_consumption() -> None:
    """The file lock in _take_prompt prevents two workers from getting the same token."""
    import multiprocessing
    import os
    import sys
    import django
    import time

    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test')
    sys.path.insert(0, '/home/amirdev/Documents/projects/novia-bot')
    django.setup()

    from apps.adminpanel import admin_panel

    def worker_take_with_barrier(user_id, results, worker_id, barrier):
        """Worker waits at barrier, then tries to take."""
        barrier.wait()  # Synchronize start
        time.sleep(0.001)  # Tiny stagger to increase interleaving chance
        token = admin_panel._take_prompt("telegram", user_id)
        results[f'worker_{worker_id}'] = {
            'token': token,
            'has_prompt': admin_panel.has_prompt("telegram", user_id)
        }

    admin_panel.clear_all()

    user_id = "lock_test_user"
    admin_panel._arm_prompt("telegram", user_id, "lock_test_token")
    assert admin_panel.has_prompt("telegram", user_id)

    manager = multiprocessing.Manager()
    results = manager.dict()
    barrier = multiprocessing.Barrier(10)

    processes = []
    for i in range(10):
        p = multiprocessing.Process(target=worker_take_with_barrier, args=(user_id, results, i, barrier))
        processes.append(p)

    for p in processes:
        p.start()
    for p in processes:
        p.join()

    successful = 0
    for k, v in results.items():
        if v['token'] is not None:
            successful += 1
            assert v['token'] == "lock_test_token"
            assert v['has_prompt'] is False

    assert successful == 1, f"Lock failed: {successful} workers got the token (expected 1)"

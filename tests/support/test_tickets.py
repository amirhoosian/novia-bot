"""The support flow, end to end (TASK 4).

A user writes **one** plain message after ``📩 پشتیبانی``; it becomes a ticket
and lands on the admin's desk with ``[💬 پاسخ] [🚫 بستن]``. The admin's next
plain message is the answer, delivered to the user's own chat. Nothing is lost
in between: the ticket row keeps the message, the answer and who answered.

Everything here runs through the real webhook, so the wiring (pending state,
sender name, ``sup:`` callbacks, admin menu label) is covered too.
"""

from __future__ import annotations

import json

import pytest

from apps.support.commands import ASK_MESSAGE, ASK_REPLY, RECEIVED, SENT, get_pending
from apps.support.models import SupportTicket

pytestmark = pytest.mark.django_db

#: The admin the tests deliver to (see ``TELEGRAM_ADMIN_USER_ID``).
ADMIN = "1008962574"
#: A plain user writing in from their own private chat.
USER = 5001


def _post(update: dict):
    """POST an update to the Telegram webhook (no secret header in tests)."""
    from django.test import Client

    return Client().post(
        "/api/v1/bridge/webhooks/telegram/",
        data=json.dumps(update),
        content_type="application/json",
    )


def _message(
    message_id: int,
    chat_id: int,
    *,
    text: str = "",
    first_name: str = "",
    username: str = "",
) -> dict:
    """Build a Telegram message update, carrying the sender's display name."""
    sender: dict = {"id": chat_id}
    if first_name:
        sender["first_name"] = first_name
    if username:
        sender["username"] = username
    message: dict = {
        "message_id": message_id,
        "chat": {"id": chat_id, "type": "private"},
        "from": sender,
    }
    if text:
        message["text"] = text
    return {"update_id": message_id, "message": message}


def _callback(data: str, chat_id: int, *, message_id: int = 5) -> dict:
    """Build a callback-query update for an inline button press."""
    return {
        "update_id": message_id,
        "callback_query": {
            "id": f"cb{message_id}",
            "from": {"id": chat_id},
            "chat_instance": "ci",
            "data": data,
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id, "type": "private"},
            },
        },
    }


def _buttons(markup: dict) -> list[tuple[str, str]]:
    """Flatten an inline keyboard into ``(label, callback_data)`` pairs."""
    return [
        (str(button.get("text", "")), str(button.get("callback_data", "")))
        for row in markup.get("inline_keyboard", [])
        for button in row
    ]


def _ticket(**fields) -> SupportTicket:
    """Create a ticket directly (when the arrival itself is not under test)."""
    values: dict = {
        "user_id": str(USER),
        "platform": "telegram",
        "message": "سلام، یک مشکل دارم",
    }
    values.update(fields)
    return SupportTicket.objects.create(**values)


def test_a_support_message_becomes_a_ticket_and_reaches_the_admin(box) -> None:
    """The user writes once; the admin gets it with the answer buttons."""
    _post(_message(1, USER, text="📩 پشتیبانی", first_name="امیر", username="amir"))
    assert any(ASK_MESSAGE in body for body in box.messages), "the bot never asked for the message"

    _post(
        _message(
            2,
            USER,
            text="سلام، نمی‌تونم وارد شم",
            first_name="امیر",
            username="amir",
        )
    )

    ticket = SupportTicket.objects.get()
    assert ticket.user_id == str(USER)
    assert ticket.platform == "telegram"
    assert ticket.message == "سلام، نمی‌تونم وارد شم"
    assert ticket.first_name == "امیر" and ticket.username == "amir"
    assert ticket.status == SupportTicket.Status.OPEN
    assert ticket.admin_reply == ""

    # The admin is notified in their own chat, with who wrote and what.
    note = next(body for body in box.messages if "پیام جدید پشتیبانی" in body)
    assert "امیر (@amir)" in note
    assert "سلام، نمی‌تونم وارد شم" in note
    assert any(chat == ADMIN and "پیام جدید پشتیبانی" in body for chat, body in box.sent)

    markup = box.keyboard_after("پیام جدید پشتیبانی")
    assert markup is not None, "the ticket arrived without a way to answer"
    buttons = dict(_buttons(markup))
    assert buttons["💬 پاسخ"] == f"sup:reply:{ticket.pk}"
    assert buttons["🚫 بستن"] == f"sup:close:{ticket.pk}"

    # And the user is told it landed.
    assert any(chat == str(USER) and RECEIVED in body for chat, body in box.sent)

    # The pending state is consumed: an ordinary follow-up stays ordinary.
    _post(_message(3, USER, text="مرسی"))
    assert SupportTicket.objects.count() == 1, "every message became a ticket"


def test_the_admin_reply_is_delivered_to_the_user(box) -> None:
    """``[💬 پاسخ]`` arms the admin; their next message reaches the user."""
    ticket = _ticket()

    _post(_callback(f"sup:reply:{ticket.pk}", chat_id=int(ADMIN)))
    assert any(ASK_REPLY in body for body in box.messages), "the admin was never asked for a reply"
    assert get_pending("telegram", ADMIN) == f"reply:{ticket.pk}"

    _post(_message(7, int(ADMIN), text="این هم پاسخ ما"))

    ticket.refresh_from_db()
    assert ticket.status == SupportTicket.Status.REPLIED
    assert ticket.admin_reply == "این هم پاسخ ما"
    assert ticket.replied_by == ADMIN
    assert ticket.replied_at is not None
    assert any(
        chat == str(USER) and f"پاسخ ادمین به تیکت #{ticket.pk}" in body for chat, body in box.sent
    ), "the answer never reached the user"
    assert any(chat == ADMIN and SENT in body for chat, body in box.sent)
    assert get_pending("telegram", ADMIN) is None, "the reply state was left armed"

    # The next message of the admin is ordinary chat again.
    _post(_message(8, int(ADMIN), text="پیام عادی دیگر"))
    assert SupportTicket.objects.count() == 1


def test_closing_a_ticket_notifies_both_sides_and_strips_the_buttons(box) -> None:
    """``[🚫 بستن]`` retires the ticket — and the row's buttons with it."""
    _post(_message(1, USER, text="📩 پشتیبانی"))
    _post(_message(2, USER, text="یک پیام برای بستن"))
    ticket = SupportTicket.objects.get()
    box.markup_edits.clear()

    _post(_callback(f"sup:close:{ticket.pk}", chat_id=int(ADMIN), message_id=9))

    ticket.refresh_from_db()
    assert ticket.status == SupportTicket.Status.CLOSED
    assert box.markup_edits and box.markup_edits[-1] == {
        "inline_keyboard": []
    }, "the [🚫 بستن] row outlived the ticket"
    assert any(chat == ADMIN and f"تیکت #{ticket.pk} بسته شد" in body for chat, body in box.sent)
    assert any(
        chat == str(USER) and f"تیکت #{ticket.pk} شما بسته شد" in body for chat, body in box.sent
    )

    # A closed ticket is closed for the reply button too.
    _post(_callback(f"sup:reply:{ticket.pk}", chat_id=int(ADMIN), message_id=9))
    assert any("بسته شده است" in body for body in box.messages)
    assert get_pending("telegram", ADMIN) is None, "a closed ticket armed the admin"


def test_the_user_can_list_and_open_their_own_tickets(box) -> None:
    """``📋 تیکت‌های من`` shows their tickets and nothing of anyone else's."""
    mine = _ticket(message="اولین پیام")
    also_mine = _ticket(message="دومین پیام")
    other = _ticket(user_id="7777", message="پیام کاربر دیگر")

    _post(_message(1, USER, text="📋 تیکت‌های من"))

    listing = next(body for body in box.messages if "تیکت‌های من" in body)
    assert f"#{mine.pk}" in listing and f"#{also_mine.pk}" in listing
    assert f"#{other.pk}" not in listing, "someone else's ticket leaked into the list"
    markup = box.keyboard_after("تیکت‌های من")
    assert markup is not None, "the list offers no way to open a ticket"
    assert dict(_buttons(markup))[f"📄 تیکت #{mine.pk}"] == f"sup:view:{mine.pk}"

    box.messages.clear()
    _post(_callback(f"sup:view:{mine.pk}", chat_id=USER))
    shown = next(body for body in box.messages if f"تیکت #{mine.pk}" in body)
    assert "اولین پیام" in shown

    # Another user's ticket stays private.
    box.messages.clear()
    _post(_callback(f"sup:view:{other.pk}", chat_id=USER))
    assert any("تعلق به شما نیست" in body for body in box.messages)


def test_the_admin_panel_lists_tickets_with_counts(box) -> None:
    """``📩 تیکت‌ها`` opens the panel: counts per status, one button each."""
    open_ticket = _ticket(message="هنوز جواب ندارد")
    _ticket(status=SupportTicket.Status.REPLIED, admin_reply="جواب داده شد")
    _ticket(status=SupportTicket.Status.CLOSED)

    _post(_message(1, int(ADMIN), text="📩 تیکت‌ها"))

    panel = next(body for body in box.messages if "تیکت‌های پشتیبانی" in body)
    assert "🟡 در انتظار پاسخ: 1" in panel
    assert "🟢 پاسخ‌داده‌شده: 1" in panel
    assert "🔒 بسته‌شده: 1" in panel
    assert "🔢 کل: 3" in panel

    markup = box.keyboard_after("تیکت‌های پشتیبانی")
    assert markup is not None, "the panel offers no way to open a ticket"
    callbacks = [data for _label, data in _buttons(markup)]
    assert f"sup:view:{open_ticket.pk}" in callbacks

    # A regular user never sees the panel.
    _post(_message(2, USER, text="📩 تیکت‌ها"))
    assert not any(
        chat == str(USER) and "تیکت‌های پشتیبانی" in body for chat, body in box.sent
    ), "the ticket panel leaked to a non-admin"

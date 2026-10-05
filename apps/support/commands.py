"""Support tickets: the user writes, the admin answers, nothing is lost.

The flow is deliberately plain text on the user side (``📩 پشتیبانی`` → the
next message *is* the ticket) and inline buttons on the admin side (``[💬 پاسخ]``
``[🚫 بستن]``), because the admin answers from the same chat the bot runs in.

A small in-memory pending store decides what the next plain message means:

``message``
    The user tapped ``📩 پشتیبانی``: their next text becomes a ticket.
``reply:<id>``
    The admin tapped ``[💬 پاسخ]``: their next text is delivered as the answer.

Navigation labels (the hard menu, the file tools, the admin panel) are never
consumed by the pending state — pressing a button must always navigate.
"""

from __future__ import annotations

import logging

from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)

#: Pending state of the message the user/admin is composing.
PENDING_MESSAGE = "message"
#: Prefix of the pending "answer ticket #id" state.
PENDING_REPLY = "reply:"
#: Prefix of the parked "who should answer?" state (the text follows it).
PENDING_TARGET = "target:"

ASK_MESSAGE = "📩 پیام خودت رو بنویس."
ASK_REPLY = "✍️ پاسخ خودت رو بنویس."
#: Professional acknowledgement sent after a ticket is filed.
RECEIVED = (
    "📩 پیام شما با موفقیت به تیم پشتیبانی ارسال شد. "
    "با توجه به حجم درخواست‌ها، ممکن است پاسخ‌دهی کمی زمان ببرد. "
    "لطفاً صبور باشید؛ به محض بررسی، جواب مستقیم همین‌جا برای شما ارسال خواهد شد."
)
SENT = "✅ پاسخ ارسال شد."
#: Asked when targeted routing is on and the user may pick an admin.
ASK_TARGET = "🎯 پیام شما به چه کسی ارسال شود؟\n\n" "یکی از گزینه‌های زیر را انتخاب کنید:"
#: Chosen when the user picks «the owner».
TARGET_OWNER = "👑 مالک اصلی ربات"
#: Prefix of the per-admin target buttons (``sup:to:<id>:<index>``).
TARGET_PREFIX = "sup:to:"
#: Key of the admin setting that enables targeted routing.
ROUTING_KEY = "routing_to_specific_admins"

#: ``platform, user id`` → what their next plain text means.
_PENDING: dict[tuple[str, str], str] = {}


def set_pending(platform: str, user_id: str, state: str) -> None:
    """Remember what the next plain message of a user means.

    Persisted to the database so every gunicorn worker sees it; the in-memory
    dict remains only as a fallback for when the table is not migrated yet.

    Args:
        platform: Platform name.
        user_id: User id.
        state: :data:`PENDING_MESSAGE` or ``reply:<ticket id>``.
    """
    from .models import PendingComposer

    _PENDING[(platform, str(user_id))] = state
    try:
        PendingComposer.objects.update_or_create(
            platform=platform,
            user_id=str(user_id),
            defaults={"state": state},
        )
    except Exception as exc:  # pragma: no cover - table missing mid-migrate
        logger.warning("Could not persist the pending state (%s)", exc)


def get_pending(platform: str, user_id: str) -> str | None:
    """Return the pending state of a user, or ``None``.

    Args:
        platform: Platform name.
        user_id: User id.

    Returns:
        The stored state, read from the database so a press handled by one
        worker is honoured by the next one.
    """
    from .models import PendingComposer

    try:
        row = PendingComposer.objects.filter(platform=platform, user_id=str(user_id)).first()
    except Exception as exc:  # pragma: no cover - table missing mid-migrate
        logger.warning("Could not read the pending state (%s)", exc)
        return _PENDING.get((platform, str(user_id)))
    if row is not None:
        return row.state
    return _PENDING.get((platform, str(user_id)))


def clear_pending(platform: str, user_id: str) -> None:
    """Forget the pending state of a user (idempotent).

    Args:
        platform: Platform name.
        user_id: User id.
    """
    from .models import PendingComposer

    _PENDING.pop((platform, str(user_id)), None)
    try:
        PendingComposer.objects.filter(platform=platform, user_id=str(user_id)).delete()
    except Exception as exc:  # pragma: no cover - table missing mid-migrate
        logger.warning("Could not clear the pending state (%s)", exc)


def clear_all() -> None:
    """Forget every pending state (used between tests)."""
    _PENDING.clear()
    try:
        from .models import PendingComposer

        PendingComposer.objects.all().delete()
    except Exception:  # pragma: no cover - table missing mid-migrate
        pass


def _stamp(value) -> str:
    """Render a timestamp as ``YYYY-MM-DD HH:MM`` without touching timezones.

    Args:
        value: A datetime or ``None``.

    Returns:
        The short stamp, or ``—`` when there is no timestamp.
    """
    if not value:
        return "—"
    return str(value).replace("T", " ")[:16]


def routing_enabled() -> bool:
    """Whether users may pick which admin their ticket goes to.

    Returns:
        ``True`` only when the owner has turned targeted routing on; the
        default is ``False``, so every ticket reaches the system owner.
    """
    from apps.core import bot_settings

    try:
        return bool(bot_settings.is_on(ROUTING_KEY))
    except Exception:  # pragma: no cover - bot_settings guards every read
        return False


def set_routing(*, enabled: bool, updated_by: str = "") -> bool:
    """Turn targeted support routing on or off (owner action).

    Args:
        enabled: ``True`` lets users choose between the owner and each admin.
        updated_by: Admin id making the change.

    Returns:
        The new state.
    """
    from apps.core import bot_settings

    bot_settings.set_value(ROUTING_KEY, "on" if enabled else "off", updated_by=updated_by)
    return routing_enabled()


def admin_targets(platform: str) -> list[tuple[str, str]]:
    """Return the admins a ticket may be addressed to.

    Args:
        platform: Platform the ticket arrived on.

    Returns:
        ``(label, admin id)`` pairs — the owner first, then each active
        sub-admin. Empty when no admin can be resolved.
    """
    targets: list[tuple[str, str]] = []
    try:
        from apps.adminpanel.models import AdminUser
        from apps.core.permissions import main_admin_id

        owner_id = main_admin_id(platform)
        if owner_id:
            targets.append((TARGET_OWNER, str(owner_id)))
        rows = AdminUser.objects.filter(platform=platform).order_by("pk")
        for index, row in enumerate(rows, start=1):
            if str(row.user_id) == str(owner_id):
                continue
            label = f"🧑‍💼 ادمین {index}"
            if row.username:
                label = f"{label} (@{str(row.username).lstrip('@')})"
            targets.append((label, str(row.user_id)))
    except Exception:  # pragma: no cover - adminpanel not migrated yet
        logger.debug("Could not list support targets", exc_info=True)
    return targets


def target_ikb() -> dict:
    """The inline keyboard asking which admin should receive the ticket."""
    from apps.platforms.bale import build_inline_markup

    rows: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for index, (label, admin_id) in enumerate(admin_targets(default_platform())):
        current.append((label, f"{TARGET_PREFIX}{admin_id}:{index}"))
        if len(current) == 2:
            rows.append(current)
            current = []
    if current:
        rows.append(current)
    if not rows:
        return build_inline_markup([])
    return build_inline_markup(rows)


def default_platform() -> str:
    """Return the platform the support flow is currently serving."""
    from apps.core.permissions import default_platform as _default

    try:
        return _default()
    except Exception:  # pragma: no cover - the registry always answers
        return "telegram"


def is_navigation(text: str) -> bool:
    """Whether ``text`` is a button label rather than a message.

    Args:
        text: Raw message text.

    Returns:
        ``True`` when it belongs to the hard menu, the file-tools menu or the
        admin panel — pressing one must navigate, never become a ticket.
    """
    label = (text or "").strip()
    if not label:
        return False
    from apps.adminpanel.keyboards import permission_keys_from_labels
    from apps.bridge.keyboards import menu_labels
    from apps.files.commands import resolve_action

    if label in menu_labels():
        return True
    if resolve_action(label) is not None:
        return True
    return bool(permission_keys_from_labels([label]))


def _markup(rows: list[list[tuple[str, str]]]) -> dict:
    """Build an inline keyboard from rows of ``(label, callback)`` pairs.

    Args:
        rows: Button rows.

    Returns:
        An ``InlineKeyboardMarkup`` body.
    """
    from apps.platforms.bale import build_inline_markup

    return build_inline_markup(rows)


def _ticket_buttons(ticket) -> dict:
    """``[💬 پاسخ] [🚫 بستن]`` — what the admin needs for a fresh ticket."""
    return _markup(
        [
            [
                ("💬 پاسخ", f"sup:reply:{ticket.pk}"),
                ("🚫 بستن", f"sup:close:{ticket.pk}"),
            ]
        ]
    )


def admin_tickets_panel() -> tuple[str, dict]:
    """Build the ``📩 تیکت‌ها`` section of the admin panel.

    Returns:
        ``(text, markup)`` — counts per status plus the most recent tickets,
        each opening the ticket view at the press of a button.
    """
    from apps.support.models import SupportTicket

    tickets = list(SupportTicket.objects.all()[:8])
    open_count = SupportTicket.objects.filter(status=SupportTicket.Status.OPEN).count()
    replied = SupportTicket.objects.filter(status=SupportTicket.Status.REPLIED).count()
    closed = SupportTicket.objects.filter(status=SupportTicket.Status.CLOSED).count()
    lines = [
        "📩 تیکت‌های پشتیبانی",
        "━━━━━━━━━━━━━━━━━",
        f"🟡 در انتظار پاسخ: {open_count}",
        f"🟢 پاسخ‌داده‌شده: {replied}",
        f"🔒 بسته‌شده: {closed}",
        f"🔢 کل: {open_count + replied + closed}",
    ]
    rows: list[list[tuple[str, str]]] = []
    if tickets:
        lines += ["", "برای باز کردن تیکت، روی آن بزنید:"]
        for ticket in tickets:
            preview = (ticket.message or "").strip().replace("\n", " ")[:24]
            rows.append(
                [(f"#{ticket.pk} {ticket.status_label} — {preview}", f"sup:view:{ticket.pk}")]
            )
    else:
        lines += ["", "هنوز تیکتی ثبت نشده است."]
    return "\n".join(lines), _markup(rows)


def _notify_admin(handler, ticket, to: str = "") -> bool:
    """Send the fresh ticket to its admin with the answer buttons.

    Args:
        handler: Command handler (provides the platform name).
        ticket: The row that was just created.
        to: The chosen admin id (targeted routing); empty sends it to the
            platform's main admin, which is the default behaviour.

    Returns:
        ``True`` when the admin was reached.
    """
    from apps.core.permissions import main_admin_id

    admin_id = to or main_admin_id(handler.platform_name)
    text = (
        "📩 پیام جدید پشتیبانی\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"👤 از: {ticket.writer}\n"
        f"🆔 ID: {ticket.user_id}\n"
        f"📅 {_stamp(ticket.created_at)}\n"
        f"💬 پیام: {ticket.message}"
    )
    if to:
        text += "\n🎯 ارجاع‌شده توسط خود کاربر"
    handler.send_screen(admin_id, text, None, markup=_ticket_buttons(ticket))
    return True


def list_tickets(handler, chat_id: str, user_id: str) -> None:
    """Show the caller their own tickets (``📋 تیکت‌های من``).

    Args:
        handler: Command handler.
        chat_id: Chat to answer in.
        user_id: Caller id.
    """
    from apps.bridge import keyboards as kb
    from apps.support.models import SupportTicket

    tickets = list(
        SupportTicket.objects.filter(user_id=str(user_id), platform=handler.platform_name)[:10]
    )
    if not tickets:
        handler.send_message(chat_id, "📋 هنوز تیکتی نداری. برای شروع روی 📩 پشتیبانی بزن.")
        return
    from apps.platforms.bale import build_inline_markup

    lines = ["📋 تیکت‌های من", "━━━━━━━━━━━━━━━━━"]
    rows: list[list[tuple[str, str]]] = []
    for ticket in tickets:
        preview = (ticket.message or "").strip().replace("\n", " ")[:30]
        lines.append(f"#{ticket.pk} • {ticket.status_label} • {preview}")
        rows.append([(f"📄 تیکت #{ticket.pk}", f"sup:view:{ticket.pk}")])
    rows.append([("🏠 منو", f"{kb.NAV_PREFIX}{kb.HOME}")])
    handler.send_screen(chat_id, "\n".join(lines), kb.HOME, markup=build_inline_markup(rows))


def _view_text(ticket) -> str:
    """Render one ticket (message + answer) for the user or the admin.

    Args:
        ticket: The ticket row.

    Returns:
        The Persian body.
    """
    lines = [
        f"📋 تیکت #{ticket.pk}",
        "━━━━━━━━━━━━━━━━━",
        f"👤 {ticket.writer}",
        f"🆔 {ticket.user_id}",
        f"📅 {_stamp(ticket.created_at)}",
        f"🟡 وضعیت: {ticket.status_label}",
        "",
        "📨 پیام:",
        ticket.message,
    ]
    if ticket.admin_reply:
        lines += ["", f"✍️ پاسخ ادمین ({_stamp(ticket.replied_at)}):", ticket.admin_reply]
    return "\n".join(lines)


def handle_support_menu_label(handler, chat_id: str, user_id: str, label: str) -> bool:
    """Handle the two support buttons of the hard main menu.

    Args:
        handler: Command handler.
        chat_id: Chat to answer in.
        user_id: Caller id.
        label: The pressed label (the legacy key or its ``MENU_V2`` twin).

    Returns:
        ``True`` when the label belonged to the support section.
    """
    if label in {"📩 پشتیبانی", "📩 پشتیبانی و تیکت", "📩 پشتیبانی و ثبت تیکت"}:
        set_pending(handler.platform_name, user_id, PENDING_MESSAGE)
        handler.send_message(chat_id, ASK_MESSAGE)
        return True
    if label == "📋 تیکت‌های من":
        list_tickets(handler, chat_id, user_id)
        return True
    return False


def handle_support_text(
    handler,
    chat_id: str,
    user_id: str,
    text: str,
    *,
    username: str = "",
    first_name: str = "",
) -> bool:
    """Turn the next plain message into a ticket or an admin answer.

    Args:
        handler: Command handler.
        chat_id: Chat the message arrived in.
        user_id: Sender id.
        text: The message body.
        username: Sender username without ``@`` (tickets only).
        first_name: Sender display name (tickets only).

    Returns:
        ``True`` when the message was consumed by the support flow.
    """
    if not FEATURE_FLAGS["SUPPORT"]:
        return False
    state = get_pending(handler.platform_name, user_id)
    if state is None:
        return False
    # A button label always navigates: cancel the pending state and let the
    # normal menu handlers have the message.
    if is_navigation(text):
        clear_pending(handler.platform_name, user_id)
        return False

    if state.startswith(PENDING_REPLY):
        return _deliver_reply(handler, chat_id, user_id, state, text)

    if state.startswith(PENDING_TARGET):
        return _ask_ticket(handler, chat_id, user_id, state, text)

    clear_pending(handler.platform_name, user_id)
    from apps.support.models import SupportTicket

    if routing_enabled() and admin_targets(handler.platform_name):
        # Targeted routing: the user first picks *who* answers, so the text is
        # parked in the pending marker and nothing typed before the choice is lost.
        set_pending(handler.platform_name, user_id, f"{PENDING_TARGET}{text}")
        handler.send_screen(chat_id, ASK_TARGET, "", markup=target_ikb())
        return True

    ticket = SupportTicket.objects.create(
        user_id=str(user_id),
        platform=handler.platform_name,
        username=(username or "").lstrip("@")[:100],
        first_name=(first_name or "")[:100],
        message=text,
        assigned_to=_owner_id(handler.platform_name),
    )
    _notify_admin(handler, ticket)
    handler.send_message(chat_id, RECEIVED)
    return True


def _owner_id(platform: str) -> str:
    """Return the system owner id for a platform (empty when unconfigured)."""
    from apps.core.permissions import main_admin_id

    try:
        return str(main_admin_id(platform) or "")
    except Exception:  # pragma: no cover - permissions never raises here
        return ""


def _ask_ticket(handler, chat_id: str, user_id: str, state: str, text: str) -> bool:
    """Handle the target picker: pick who answers, or let the user type on.

    Args:
        handler: Command handler.
        chat_id: Chat the picker is shown in.
        user_id: Author id.
        state: The pending marker (``target:<parked text>``).
        text: Any extra text typed while the picker was open.

    Returns:
        ``True`` (always — the message was consumed).
    """
    from apps.support.models import SupportTicket

    parked = state[len(PENDING_TARGET) :]
    body = f"{parked}\n{text}".strip() if text else parked
    if not body:
        # The user pressed the picker with nothing written: ask again.
        handler.send_screen(chat_id, ASK_TARGET, "", markup=target_ikb())
        return True

    clear_pending(handler.platform_name, user_id)
    ticket = SupportTicket.objects.create(
        user_id=str(user_id),
        platform=handler.platform_name,
        message=body,
    )
    _notify_admin(handler, ticket)
    handler.send_message(chat_id, RECEIVED)
    return True


def _deliver_reply(handler, chat_id: str, user_id: str, state: str, text: str) -> bool:
    """Save an admin answer, send it to the user and confirm it.

    Args:
        handler: Command handler.
        chat_id: Chat the answer was typed in.
        user_id: Admin id.
        state: The pending state carrying the ticket id.
        text: The answer body.

    Returns:
        ``True`` (always — the message was consumed).
    """
    from apps.support.models import SupportTicket

    clear_pending(handler.platform_name, user_id)
    try:
        ticket = SupportTicket.objects.get(pk=int(state.split(":", 1)[1]))
    except (SupportTicket.DoesNotExist, ValueError):
        handler.send_message(chat_id, "❌ این تیکت دیگر وجود ندارد.")
        return True

    if ticket.status == SupportTicket.Status.CLOSED:
        handler.send_message(chat_id, f"🔒 تیکت #{ticket.pk} بسته شده است.")
        return True

    from django.utils import timezone

    ticket.admin_reply = text
    ticket.status = SupportTicket.Status.REPLIED
    ticket.replied_at = timezone.now()
    ticket.replied_by = str(user_id)
    ticket.save(update_fields=["admin_reply", "status", "replied_at", "replied_by"])

    handler.send_message(
        ticket.user_id,
        f"📨 پاسخ ادمین به تیکت #{ticket.pk}:\n━━━━━━━━━━━━━━━━━\n{text}",
    )
    handler.send_message(chat_id, SENT)
    return True


def _pick_target(handler, chat_id: str, user_id: str, ref: str) -> None:
    """File the parked ticket for the admin the user just chose.

    Args:
        handler: Command handler.
        chat_id: Chat the picker was shown in.
        user_id: Author id.
        ref: ``<admin id>:<index>`` from the button's ``callback_data``.
    """
    from apps.support.models import SupportTicket

    admin_id = ref.split(":", 1)[0] if ref else ""
    if not admin_id:
        handler.send_screen(chat_id, ASK_TARGET, "", markup=target_ikb())
        return

    state = get_pending(handler.platform_name, user_id) or ""
    parked = state[len(PENDING_TARGET) :] if state.startswith(PENDING_TARGET) else ""
    clear_pending(handler.platform_name, user_id)
    if not parked:
        # Nothing was written before the choice — ask for the message again.
        handler.send_message(chat_id, ASK_MESSAGE)
        return

    ticket = SupportTicket.objects.create(
        user_id=str(user_id),
        platform=handler.platform_name,
        message=parked,
        assigned_to=admin_id,
    )
    _notify_admin(handler, ticket, to=admin_id)
    handler.send_message(chat_id, RECEIVED)


def _may_answer(user_id: str, platform: str) -> bool:
    """Whether ``user_id`` may reply to / close tickets.

    Args:
        user_id: Caller id.
        platform: Platform name.

    Returns:
        ``True`` for the main admin and for sub-admins holding ``tickets``.
    """
    from apps.core.permissions import has_permission

    try:
        return has_permission(str(user_id), "tickets", platform)
    except Exception:  # pragma: no cover - adminpanel not migrated yet
        return False


def handle_support_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Handle ``sup:reply/close/view/list`` presses.

    Args:
        platform: Platform name.
        callback_data: The pressed ``callback_data``.
        callback_query_id: Id used to acknowledge the press.
        user_id: Who pressed.
        chat_id: Chat the button belongs to.
        message_id: Message carrying the button, when known.
    """
    from apps.support.models import SupportTicket

    action = callback_data.split(":", 2)
    name = action[1] if len(action) > 1 else ""
    ref = action[2] if len(action) > 2 else ""

    handler = _handler(platform)
    if handler is None:  # pragma: no cover - platform always registered
        return
    _ack(platform, callback_query_id)

    if name == "list":
        list_tickets(handler, chat_id, user_id)
        return

    if name == "to":
        _pick_target(handler, chat_id, user_id, ref)
        return

    try:
        ticket = SupportTicket.objects.get(pk=int(ref))
    except (SupportTicket.DoesNotExist, ValueError):
        handler.send_message(chat_id, "❌ این تیکت دیگر وجود ندارد.")
        return

    if name == "view":
        _show_view(handler, chat_id, user_id, ticket, platform)
        return

    # ``reply`` and ``close`` are staff actions.
    if not _may_answer(user_id, platform):
        handler.send_message(chat_id, "⛔️ این عملیات فقط برای مدیران است.")
        return

    if name == "reply":
        if ticket.status == SupportTicket.Status.CLOSED:
            handler.send_message(chat_id, f"🔒 تیکت #{ticket.pk} بسته شده است.")
            return
        set_pending(platform, user_id, f"{PENDING_REPLY}{ticket.pk}")
        handler.send_message(chat_id, ASK_REPLY)
        return

    if name == "close":
        _close(handler, platform, ticket, chat_id, message_id)
        return


def _handler(platform: str):
    """Return the command handler of a platform (``None`` when unknown)."""
    from apps.bridge.commands import get_command_handler

    return get_command_handler(platform)


def _ack(platform: str, callback_query_id: str) -> None:
    """Stop the button spinner (best effort).

    Args:
        platform: Platform name.
        callback_query_id: Id to acknowledge.
    """
    if not callback_query_id:
        return
    try:
        from apps.platforms.registry import get_connector

        get_connector(platform).answer_callback_query(callback_query_id, "")
    except Exception:  # pragma: no cover - a missing toast is not an error
        logger.debug("Could not answer callback query", exc_info=True)


def _show_view(handler, chat_id: str, user_id: str, ticket, platform: str) -> None:
    """Show one ticket: any ticket for staff, only their own for a user.

    Args:
        handler: Command handler.
        chat_id: Chat to answer in.
        user_id: Caller id.
        ticket: The ticket row.
        platform: Platform name.
    """
    from apps.bridge import keyboards as kb
    from apps.platforms.bale import build_inline_markup

    staff = _may_answer(user_id, platform)
    if not staff and (ticket.user_id != str(user_id) or ticket.platform != handler.platform_name):
        handler.send_message(chat_id, "⛔️ این تیکت متعلق به شما نیست.")
        return

    rows: list[list[tuple[str, str]]] = []
    if staff and ticket.status != ticket.Status.CLOSED:
        rows.append(
            [
                ("💬 پاسخ", f"sup:reply:{ticket.pk}"),
                ("🚫 بستن", f"sup:close:{ticket.pk}"),
            ]
        )
    rows.append([("🔙 لیست تیکت‌ها", "sup:list"), ("🏠 منو", f"{kb.NAV_PREFIX}{kb.HOME}")])
    handler.send_screen(chat_id, _view_text(ticket), kb.HOME, markup=build_inline_markup(rows))


def _close(handler, platform: str, ticket, chat_id: str, message_id: str) -> None:
    """Close a ticket: strip its buttons, tell both sides.

    Args:
        handler: Command handler.
        platform: Platform name.
        ticket: The ticket row.
        chat_id: Chat the button was pressed in.
        message_id: Message carrying ``[🚫 بستن]``.
    """
    from apps.support.models import SupportTicket

    ticket.status = SupportTicket.Status.CLOSED
    ticket.save(update_fields=["status"])

    if message_id and str(message_id).isdigit():
        try:
            from apps.platforms.registry import get_connector

            get_connector(platform).edit_message_reply_markup(  # type: ignore[attr-defined]
                chat_id, int(message_id), {"inline_keyboard": []}
            )
        except Exception:  # pragma: no cover - a stale keyboard is cosmetic
            logger.debug("Could not strip the ticket buttons", exc_info=True)

    handler.send_message(chat_id, f"🔒 تیکت #{ticket.pk} بسته شد.")
    handler.send_message(ticket.user_id, f"🔒 تیکت #{ticket.pk} شما بسته شد.")


__all__ = [
    "ASK_MESSAGE",
    "ASK_REPLY",
    "PENDING_MESSAGE",
    "PENDING_REPLY",
    "RECEIVED",
    "SENT",
    "admin_tickets_panel",
    "clear_all",
    "clear_pending",
    "get_pending",
    "handle_support_callback",
    "handle_support_menu_label",
    "handle_support_text",
    "is_navigation",
    "list_tickets",
    "set_pending",
]

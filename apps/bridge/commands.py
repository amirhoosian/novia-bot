"""Bot command handlers registry for platform webhooks."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable

from apps.core.decorators import feature_ready
from apps.core.permissions import platform_enabled
from apps.core.status_report import build_status_report
from config.feature_flags import FEATURE_FLAGS

from . import keyboards as kb

logger = logging.getLogger(__name__)

#: Transient status shown while the AI works (rule: removed the moment the
#: answer lands, so the chat keeps no lingering "processing" line).
AI_STATUS_TEXT = "⏳ در حال پردازش با هوش مصنوعی..."


class CommandHandler(ABC):
    """Base class for platform-specific command handlers."""

    platform_name: str = ""

    @abstractmethod
    def send_message(self, chat_id: str, text: str) -> None:
        """Send a message to a chat."""
        raise NotImplementedError

    def send_screen(
        self,
        chat_id: str,
        text: str,
        screen: str | None = None,
        markup: dict | None = None,
        user_id: str = "",
    ) -> None:
        """Send ``text`` together with an inline ("glass") keyboard.

        Never raises: if the platform cannot deliver the markup (missing
        method, unknown screen, network error) the message is retried as
        plain text so a UI problem can never swallow a reply.

        Args:
            chat_id: Target chat id.
            text: Message body.
            screen: Screen id from :mod:`apps.bridge.keyboards` (default: home).
            markup: Explicit keyboard; overrides the screen's default.
            user_id: Viewer id, so the owner keeps buttons for services they
                have switched off.
        """
        target = screen or kb.HOME
        try:
            from .nav import show_screen

            show_screen(
                platform=self.platform_name,
                chat_id=chat_id,
                screen=target,
                text=text,
                markup=(
                    markup
                    if markup is not None
                    else (
                        kb.keyboard_for(target)
                        or kb.main_menu_ikb(user_id=user_id, platform=self.platform_name)
                    )
                ),
                message_id="",
            )
        except Exception:
            logger.exception("Inline keyboard failed for screen %s; sending plain text", target)
            self.send_message(chat_id, text)

    def send_keyboard(
        self, chat_id: str, text: str, keyboard: list[list[str]], placeholder: str = ""
    ) -> None:
        """Send ``text`` together with a hard (reply) keyboard.

        The hard keyboard is how the main menu stays under the user's thumbs
        during every "now send me something" state, so a failure to attach it
        must never swallow the message itself.

        Args:
            chat_id: Target chat id.
            text: Message body.
            keyboard: Rows of button labels.
            placeholder: Optional placeholder for the text input field.
        """
        try:
            from apps.platforms.registry import get_connector

            # Not every connector declares the hard keyboard on the base
            # class; it is detected at runtime like the other extras.
            get_connector(self.platform_name).send_message_with_keyboard(  # type: ignore[attr-defined]
                str(chat_id), text, keyboard, placeholder=placeholder
            )
        except Exception:  # pragma: no cover - the glass menu below still lands
            logger.debug("Could not attach the reply keyboard", exc_info=True)

    def ai_status_start(self, chat_id: str) -> str:
        """Show the transient "AI is working" status message.

        Part of the zero-clutter lifecycle: a multi-step AI task shows the
        status while it works and :meth:`ai_status_end` removes it as soon as
        the answer is out — never a leftover processing line, never a bare
        spinner.

        Args:
            chat_id: Chat the task runs in.

        Returns:
            The status message id to pass to :meth:`ai_status_end`, or ``""``
            when the status could not be sent (never raises).
        """
        if not FEATURE_FLAGS["PANEL_LIFECYCLE"]:
            # [DISABLED:PANEL_LIFECYCLE] answers go out without a status line.
            # Re-enable: FEATURE_PANEL_LIFECYCLE=true
            return ""
        try:
            from apps.platforms.registry import get_connector

            connector = get_connector(self.platform_name)
            send_with_id = getattr(connector, "send_message_with_id", None)
            if send_with_id is None:  # pragma: no cover - connector without the extra
                return ""
            return str(send_with_id(str(chat_id), AI_STATUS_TEXT) or "")
        except Exception:  # pragma: no cover - a missing status is cosmetic
            logger.debug("Could not send the AI processing status", exc_info=True)
            return ""

    def ai_status_end(self, chat_id: str, message_id: str) -> None:
        """Remove the transient status message (idempotent, never raises).

        Args:
            chat_id: Chat the status was sent to.
            message_id: Id returned by :meth:`ai_status_start`.
        """
        mid = str(message_id or "").strip()
        if not mid.lstrip("-").isdigit():
            return
        try:
            from apps.platforms.registry import get_connector

            get_connector(self.platform_name).delete_message(str(chat_id), int(mid))
        except Exception:  # pragma: no cover - a leftover status is cosmetic
            logger.debug("Could not remove the AI processing status", exc_info=True)

    def handle_start(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /start command.

        The welcome goes out with the inline menu (as always), followed by one
        message carrying the persistent hard keyboard — Telegram keeps it
        visible for the rest of the conversation (``is_persistent``).

        A ``/start <payload>`` deep link is the platform's referral/invite
        entry point: the payload is recorded as a ``referral`` event before
        the welcome goes out.
        """
        parts = str(_command or "").split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            from apps.logs.models import EventLog
            from apps.logs.services import EventLogService

            payload = parts[1].strip()[:64]
            EventLogService.record(
                event=EventLog.REFERRAL,
                summary="🔗 {who} از لینک دعوت استفاده کرد: " + payload,
                user_id=str(user_id),
                platform=self.platform_name,
                detail={"payload": payload},
            )
        welcome_msg = kb.greeting_for(user_id, self.platform_name)
        self.send_screen(
            chat_id,
            welcome_msg,
            kb.HOME,
            user_id=user_id,
        )
        # Role-based keyboard: admins get the extra ⚙️ trigger row (dynamic
        # RBAC — a regular user's keyboard never mentions the admin panel).
        self.send_keyboard(
            chat_id, kb.menu_intro(), kb.menu_keyboard_for(user_id, self.platform_name)
        )

    def handle_help(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /help command."""
        help_msg = self.get_help_message()
        self.send_screen(chat_id, help_msg, kb.HELP)

    def handle_link(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /link command."""
        link_msg = self.get_link_message(user_id)
        self.send_message(chat_id, link_msg)

    def handle_send(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /send command."""
        send_msg = self.get_send_message()
        self.send_message(chat_id, send_msg)

    def handle_ask(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /ask command - to be implemented by subclasses."""
        raise NotImplementedError

    def handle_reset(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /reset command - to be implemented by subclasses."""
        raise NotImplementedError

    def handle_about(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /about command."""
        about_msg = self.get_about_message()
        self.send_screen(chat_id, about_msg, kb.ABOUT)

    def handle_subscribe(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /subscribe command - to be implemented by subclasses."""
        raise NotImplementedError

    def get_welcome_message(self, user_id: str) -> str:
        """Override to customize welcome message."""
        return (
            "🎉 Welcome!\n\n"
            "I'm your student AI assistant.\n"
            "Tap a button below to get started — no commands to type:\n"
            "🤖 AI • 🧰 File tools • 👛 Wallet • ⭐ Plans\n\n"
            "The keys at the bottom of the chat stay available all the time."
        )

    def get_help_message(self) -> str:
        """Override to customize help message."""
        return (
            "📖 Usage Guide:\n\n"
            "• /start — Welcome message\n"
            "• /help — This help\n"
            "• /ask «question» — Ask the AI a question\n"
            "• /reset — Clear your chat history\n"
            "• /about — Bot information\n\n"
            "For more help: /start"
        )

    def get_link_message(self, user_id: str) -> str:
        """Override to customize link message."""
        return f"🔗 Your ID: {user_id}\n\nShare this ID to link your account."

    def get_send_message(self) -> str:
        """Override to customize send message."""
        return (
            "📁 To send a file:\n\n"
            "1. Send your file here\n"
            "2. Choose target platform\n"
            "3. Wait for completion..."
        )

    def get_about_message(self) -> str:
        """Override to customize about message."""
        return (
            "ℹ️ About this bot\n\n"
            "Name: Novia Bot (Student AI)\n"
            "Platform: Bale Messenger\n"
            "AI: DeepSeek V3.2 / GLM-4.5\n"
            "Version: 1.0.0"
        )

    def get_subscribe_message(self) -> str:
        """Override to customize subscribe message."""
        return (
            "💎 Premium Subscriptions\n\n"
            "Currently only the free tier is available. Paid features coming soon:\n\n"
            "• **Basic** — Faster responses, longer history\n"
            "• **Pro** — Access to advanced models, priority queue\n"
            "• **Yearly** — 20% discount, priority support\n\n"
            "For launch updates: /about"
        )

    def handle_unknown_command(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle unknown commands."""
        msg = (
            f"❌ دستور «{command}» شناخته نشد.\n\n"
            "از دکمه‌های زیر استفاده کنید — برای همه بخش‌ها دکمه وجود دارد."
        )
        self.send_screen(chat_id, msg, kb.HOME)

    def handle_command(self, chat_id: str, user_id: str, command: str) -> None:
        """
        Route command to appropriate handler.

        Args:
            chat_id: Chat identifier
            user_id: User identifier
            command: Command string (e.g., "/help")
        """
        # Only the command *name* is case-folded; the arguments keep their case
        # so that text commands (/ask ...), file names and codes stay intact.
        command_name = command.strip().split(maxsplit=1)[0].lower() if command.strip() else ""

        handlers: dict[str, Callable] = {
            "/start": self.handle_start,
            "/help": self.handle_help,
            "/about": self.handle_about,
            "/status": self.handle_status,
            "/subscribe": self.handle_subscribe,
        }
        if FEATURE_FLAGS["SUBSCRIPTION"]:
            handlers["/plans"] = self.handle_plans
            handlers["/my_subscription"] = self.handle_my_subscription
            handlers["/cancel_subscription"] = self.handle_cancel_subscription
        if FEATURE_FLAGS["WALLET"]:
            handlers["/wallet"] = self.handle_wallet
            handlers["/history"] = self.handle_history
            handlers["/deposit"] = self.handle_deposit
            handlers["/topup"] = self.handle_topup
        if FEATURE_FLAGS["ADMIN_PANEL"]:
            from apps.adminpanel.commands import ADMIN_COMMANDS

            for name, admin_handler in ADMIN_COMMANDS.items():
                handlers[name] = lambda chat_id, user_id, cmd, _fn=admin_handler: _fn(
                    self, chat_id, user_id, cmd
                )
        if FEATURE_FLAGS["SUBSCRIPTION"]:
            from apps.payments.commands import (
                handle_admin_payment_history,
                handle_admin_payment_info,
                handle_admin_payments,
                handle_admin_setcard,
                handle_my_payments,
            )

            for name, fn in (
                ("/my_payments", handle_my_payments),
                ("/admin_payments", handle_admin_payments),
                ("/admin_setcard", handle_admin_setcard),
                ("/admin_payment_info", handle_admin_payment_info),
                ("/admin_payment_history", handle_admin_payment_history),
            ):
                handlers[name] = lambda c, u, cmd, _fn=fn: _fn(self, c, u, cmd)
        if FEATURE_FLAGS["FILES"]:
            from apps.files.commands import handle_file_action, handle_files_help
            from apps.files.models import FileAction

            handlers["/files"] = lambda c, u, cmd: handle_files_help(self, c, u, cmd)
            for file_action in FileAction.values:
                handlers[f"/{file_action}"] = lambda c, u, cmd, _fn=handle_file_action: _fn(
                    self, c, u, cmd
                )
            if FEATURE_FLAGS["URL_UPLOADER"]:
                from apps.files.remote import handle_download

                handlers["/download"] = lambda c, u, cmd: handle_download(self, c, u, cmd)
        # [DISABLED:MULTI_PLATFORM_LINK] /link belongs to the account-linking flow.
        # Re-enable: FEATURE_MULTI_PLATFORM_LINK=true
        if FEATURE_FLAGS["MULTI_PLATFORM_LINK"]:
            handlers["/link"] = self.handle_link
        # [DISABLED:FILE_TRANSFER] /send explains the file-transfer flow.
        # Re-enable: FEATURE_FILE_TRANSFER=true
        if FEATURE_FLAGS["FILE_TRANSFER"]:
            handlers["/send"] = self.handle_send
        # AI commands (always enabled in v1)
        if FEATURE_FLAGS["AI_ASK"]:
            handlers["/ask"] = self.handle_ask
            handlers["/reset"] = self.handle_reset
            handlers["/summarize"] = self.handle_summarize
            handlers["/translate"] = self.handle_translate

        handler = handlers.get(command_name)
        if handler:
            try:
                # Pass the full command text so handlers like handle_ask can parse arguments
                handler(chat_id, user_id, command)
            except Exception as e:
                logger.error(f"Error handling command {command_name}: {str(e)}")
                from apps.core.errors import record_error

                record_error(
                    source="command",
                    endpoint=command_name,
                    exc=e,
                    user_id=str(user_id),
                    platform=self.platform_name,
                    context={"command": str(command)[:200], "chat_id": str(chat_id)},
                )
                self.send_message(
                    chat_id, "⚠️ خطایی رخ داد. لطفاً دوباره تلاش کنید یا /status بزنید."
                )
        else:
            self.handle_unknown_command(chat_id, user_id, command_name)

    def handle_admin_menu_text(self, chat_id: str, user_id: str, text: str) -> bool:
        """Handle a pressed admin-menu button label (non-command text).

        The operational Admin panel prompt (user search, balance amount,
        message body or reason) is consumed first; a leftover label is then
        routed to the legacy section menu. A prompt that declines the message
        (a search prompt seeing a reply-keyboard label) falls through instead
        of swallowing the navigation press.

        Args:
            chat_id: Chat id.
            user_id: Caller id.
            text: The pressed label or typed answer.

        Returns:
            ``True`` when the text belonged to the admin menu.
        """
        from apps.adminpanel import admin_panel
        from apps.adminpanel.commands import handle_admin_menu_text

        if admin_panel.has_prompt(self.platform_name, user_id):
            if admin_panel.handle_text(self, chat_id, user_id, text):
                return True
        return handle_admin_menu_text(self, chat_id, user_id, text)

    def handle_status(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /status — a compact report of platforms and services."""
        self.send_screen(chat_id, build_status_report(), kb.STATUS)

    def handle_mini(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /mini — open the Telegram Mini App in an in-app browser."""
        import os

        from apps.platforms.registry import get_connector

        url = os.getenv("MINIAPP_URL", "").strip()
        if not url:
            self.send_message(
                chat_id,
                "🚧 اپلیکیشن کوچک هنوز راه‌اندازی نشده است.\n" "برای دیدن پلن‌ها: /plans",
            )
            return
        try:
            get_connector(self.platform_name).send_webapp_button(
                str(chat_id), "📦 پلن‌های اشتراک", "🚀 باز کردن", url
            )
        except Exception as exc:
            logger.exception("Could not send the mini app button")
            self.send_message(chat_id, f"⚠️ ارسال دکمه اپلیکیشن ممکن نشد: {exc}")

    def handle_plans(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /plans — the plans dashboard (status + tiers + checkout)."""
        if FEATURE_FLAGS["USER_DASHBOARDS"]:
            from .dashboard import show_plans

            show_plans(self, chat_id, user_id)
            return
        # [DISABLED:USER_DASHBOARDS] the legacy flat plan list with act:buy:
        # buttons (no status header, no inline balance check).
        # Re-enable: FEATURE_USER_DASHBOARDS=true
        from apps.subscriptions.services import SubscriptionService

        plans = SubscriptionService.active_plans()
        if not plans:
            self.send_screen(chat_id, "🚧 فهرست پلن‌ها هنوز آماده نشده است.", kb.PLANS)
            return
        lines = ["📦 پلن‌های موجود:", ""]
        buy_buttons: list[tuple[str, str]] = []
        for plan in plans:
            price = "رایگان" if plan.is_free else f"{plan.price:,} ریال"
            buy_buttons.append(
                (f"{plan.title} — {'رایگان' if plan.is_free else f'{plan.price:,}'}", plan.code)
            )
            lines.append(
                f"• {plan.title} — {price}\n"
                f"  مدت: {plan.duration_days} روز\n"
                f"  کد: {plan.code}"
            )
        lines += ["", "برای خرید یک دکمه را بزنید یا بنویسید: /subscribe «کد پلن»"]
        self.send_screen(
            chat_id,
            "\n\n".join(lines),
            kb.PLANS,
            markup=kb.plans_ikb(buy_buttons),
        )

    def handle_my_subscription(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /my_subscription — show the user's current subscription."""
        from apps.subscriptions.services import SubscriptionService

        subscription = SubscriptionService.get(user_id=user_id, platform=self.platform_name)
        if subscription is None:
            self.send_screen(
                chat_id,
                "ℹ️ شما هنوز اشتراک فعالی ندارید.\nبرای دیدن پلن‌ها: /plans",
                kb.MY_SUB,
            )
            return
        if not subscription.is_valid:
            self.send_screen(
                chat_id,
                "⏳ اشتراک شما منقضی یا غیرفعال شده است.\nبرای تمدید: /subscribe",
                kb.MY_SUB,
            )
            return
        plan = subscription.plan
        title = plan.title if plan else "—"
        expiry = subscription.expires_at.strftime("%Y-%m-%d") if subscription.expires_at else "—"
        self.send_screen(
            chat_id,
            f"⭐ اشتراک شما\n\n"
            f"پلن: {title}\n"
            f"وضعیت: فعال\n"
            f"روز باقی‌مانده: {subscription.remaining_days}\n"
            f"انقضا: {expiry}",
            kb.MY_SUB,
        )

    def handle_cancel_subscription(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /cancel_subscription — cancel the user's subscription."""
        from apps.subscriptions.services import SubscriptionService

        if SubscriptionService.cancel(user_id=user_id, platform=self.platform_name):
            self.send_screen(
                chat_id,
                "🚫 اشتراک شما لغو شد.\n" "هر زمان خواستید دوباره فعال کنید: /subscribe",
                kb.SUBS,
            )
        else:
            self.send_screen(chat_id, "ℹ️ اشتراک فعالی برای لغو پیدا نشد.", kb.SUBS)

    def handle_wallet(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /wallet — the wallet dashboard (balance + history + top-up)."""
        if FEATURE_FLAGS["USER_DASHBOARDS"]:
            from .dashboard import show_wallet

            show_wallet(self, chat_id, user_id)
            return
        # [DISABLED:USER_DASHBOARDS] the legacy one-card wallet text.
        # Re-enable: FEATURE_USER_DASHBOARDS=true
        from apps.wallet.services import WalletService

        wallet = WalletService.get_wallet(user_id=user_id, platform=self.platform_name)
        self.send_screen(
            chat_id,
            f"👛 کیف پول شما\n\n"
            f"موجودی: {wallet.formatted_balance}\n"
            f"شماره کیف پول: {wallet.pk}\n\n"
            f"برای مشاهده تراکنش‌ها: /history\n"
            f"برای شارژ کیف پول با مدیر تماس بگیرید.",
            kb.WALLET,
        )

    def get_topup_message(self) -> str:
        """Build the wallet top-up instructions.

        Returns:
            English text; the platform subclass overrides it with Persian.
        """
        from apps.payments.topup import TopUpError, TopUpService

        card_error = ""
        try:
            card = TopUpService.card_details()
        except TopUpError as exc:
            card = None
            card_error = str(exc)
        lines = [
            "⬆️ Wallet top-up",
            "━━━━━━━━━━━━━━━━━",
            "",
            "Tap the button below to top up online in the Mini App.",
            "Or send the amount and the receipt photo right here:",
            "/topup «amount in rials»",
            "",
        ]
        if card:
            lines += [
                "Card payment:",
                f"Card: {card['number']}",
                f"Name: {card['holder']}",
                f"Bank: {card['bank'] or '—'}",
            ]
        else:
            lines.extend(
                [
                    card_error,
                    "Card-to-card payment is unavailable until valid card details are configured.",
                ]
            )
        return "\n".join(lines)

    def handle_topup(self, chat_id: str, user_id: str, command: str = "") -> None:
        """Handle /topup [amount] — top up online, or start a card receipt.

        With an amount the row is created straight away so the very next
        photo the user sends can be attached to it as the receipt; without
        one this only explains the options (and offers the Mini App button).
        """
        import os

        from apps.payments.topup import PendingTopUp, TopUpError, TopUpService
        from apps.platforms.registry import get_connector

        args = str(command).split()
        amount = int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else 0
        if amount:
            try:
                card = TopUpService.card_details()
                topup = TopUpService.create(
                    user_id=user_id,
                    amount=amount,
                    platform=self.platform_name,
                    method="card",
                    username=str(user_id),
                )
            except TopUpError as exc:
                self.send_message(chat_id, f"❌ {exc}"                )
                return
            self.send_message(
                chat_id,
                "💳 پرداخت کارت به کارت\n"
                "━━━━━━━━━━━━━━━━━\n"
                f"مبلغ دقیق: {topup.amount:,} ریال\n"
                f"شماره کارت مقصد: {card['number']}\n"
                f"به نام: {card['holder']}\n"
                f"بانک: {card['bank'] or '—'}\n\n"
                "ابتدا همین مبلغ را واریز کنید، سپس تصویر رسید JPG/PNG را ارسال کنید.",
            )
            PendingTopUp.set(self.platform_name, user_id, topup.pk)
            return

        self.send_screen(chat_id, self.get_topup_message(), kb.WALLET)
        url = os.getenv("MINIAPP_URL", "").strip()
        if not url:
            return
        try:
            get_connector(self.platform_name).send_webapp_button(
                str(chat_id), "⬆️ شارژ کیف پول", "🚀 شارژ در اپ", url
            )
        except Exception:  # pragma: no cover - cosmetic: instructions already sent
            logger.exception("Could not send the top-up app button")

    def handle_history(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /history — show the last wallet transactions."""
        from apps.wallet.services import WalletService

        rows = WalletService.history(user_id=user_id, platform=self.platform_name, limit=10)
        if not rows:
            self.send_screen(
                chat_id, "📄 هنوز هیچ تراکنشی در کیف پول شما ثبت نشده است.", kb.HISTORY
            )
            return
        lines = ["📄 آخرین تراکنش‌های کیف پول شما:", ""]
        for row in rows:
            sign = "➕" if row.amount >= 0 else "➖"
            lines.append(
                f"{sign} {abs(row.amount):,} — {row.get_type_display()}\n"
                f"   {row.description or '—'}\n"
                f"   موجودی پس از تراکنش: {row.balance_after:,}"
            )
        self.send_screen(chat_id, "\n\n".join(lines), kb.HISTORY)

    def handle_deposit(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /deposit <user_id> <amount> [description] — admin only."""
        from apps.core.permissions import ensure_permission
        from apps.wallet.services import WalletError, WalletService

        args = command.split()
        if len(args) < 3:
            self.send_message(
                chat_id,
                "ℹ️ نحوه استفاده:\n/deposit «شناسه کاربر» «مبلغ» [توضیح]\n\n"
                "مثال: /deposit 123456 50000 شارژ تستی",
            )
            return
        target_id, raw_amount = args[1], args[2]
        description = " ".join(args[3:]) or "واریز توسط مدیر"

        perm = ensure_permission(self, chat_id, user_id, "wallet")
        if not perm:
            return

        try:
            txn = WalletService.deposit(
                user_id=target_id,
                amount=raw_amount,
                platform=self.platform_name,
                description=description,
                performed_by=user_id,
            )
        except WalletError as exc:
            self.send_message(chat_id, f"❌ {exc}")
            return

        self.send_message(
            chat_id,
            f"✅ واریز انجام شد.\n"
            f"کاربر: {target_id}\n"
            f"مبلغ: {txn.amount:,}\n"
            f"موجودی جدید: {txn.balance_after:,}",
        )


class BaleCommandHandler(CommandHandler):
    """Farsi messages for Bale platform."""

    platform_name = "bale"

    def __init__(self):
        from apps.platforms.bale import BaleConnector

        self.connector = BaleConnector()

    def send_message(self, chat_id: str, text: str) -> None:
        """Send a message via Bale.

        Network/API failures (expired token, outage, bad chat id) are logged
        and swallowed: the webhook must always return 200 so Bale does not
        retry a message we already handled.

        Args:
            chat_id: Target chat id.
            text: Message text.
        """
        try:
            self.connector.send_message(chat_id, text)
        except Exception:
            logger.exception("Could not send message to %s", chat_id)

    def get_welcome_message(self, user_id: str) -> str:
        return (
            "🎉 خوش‌آمدید!\n\n"
            "من دستیار هوش مصنوعی دانشجویی نویدیا هستم.\n"
            "برای شروع فقط یکی از دکمه‌های زیر را بزنید — نیازی به تایپ دستور نیست:\n"
            "🤖 هوش مصنوعی • 🧰 ابزار فایل • 👛 کیف پول • ⭐ اشتراک\n\n"
            "👇 دکمه‌های پایین صفحه همیشه در دسترس شما هستند."
        )

    def get_help_message(self) -> str:
        """Persian help text covering every Telegram-facing command."""
        return (
            "📖 راهنمای ربات نویدیا (تلگرام)\n\n"
            "🏠 پایه\n"
            "• /start — پیام خوش‌آمدگویی\n"
            "• /help — همین راهنما\n"
            "• /about — درباره ربات\n"
            "• /status — وضعیت سرویس‌ها\n"
            "• /reset — پاک کردن تاریخچه چت\n"
            "• /mini — باز کردن اپلیکیشن کوچک\n\n"
            "🤖 هوش مصنوعی\n"
            "• /ask «سوال» — پرسش از هوش مصنوعی\n"
            "• /summarize «متن» — خلاصه‌سازی\n"
            "• /translate «زبان» «متن» — ترجمه (en یا fa)\n\n"
            "💳 اشتراک و پرداخت\n"
            "• /plans — فهرست پلن‌ها\n"
            "• /subscribe «کد پلن» — خرید با کارت به کارت\n"
            "• /my_subscription — وضعیت اشتراک\n"
            "• /cancel_subscription — لغو اشتراک\n"
            "• /my_payments — پرداخت‌های من\n\n"
            "👛 کیف پول\n"
            "• /wallet — موجودی\n"
            "• /history — تراکنش‌ها\n\n"
            "🧰 ابزارهای آفلاین فایل (بدون نیاز به اینترنت)\n"
            "• /extract /wordcount /convert /ocr\n"
            "• /merge /split /compress\n"
            "• /upper /lower /trim /count /dedupe\n\n"
            "برای جزئیات بیشتر: /files"
        )

    def get_topup_message(self) -> str:
        """Persian top-up instructions (online gateway first, card second)."""
        from apps.payments.topup import TopUpError, TopUpService

        card_error = ""
        try:
            card = TopUpService.card_details()
        except TopUpError as exc:
            card = None
            card_error = str(exc)
        lines = ["⬆️ شارژ کیف پول", "━━━━━━━━━━━━━━━━━", ""]
        lines += [
            "🌐 پرداخت آنلاین (زرین‌پال یا آیدی‌پی):",
            "دکمه زیر را بزنید و مبلغ را انتخاب کنید.",
            "",
            "یا همین‌جا مبلغ را مشخص کنید و رسید بفرستید:",
            "/topup «مبلغ به ریال»",
            "",
        ]
        if card:
            lines += [
                "💳 کارت به کارت:",
                f"شماره کارت: {card['number']}",
                f"به نام: {card['holder']}",
                f"بانک: {card['bank'] or '—'}",
                "",
                "رسید واریز را بعد از /topup بفرستید تا مدیر تایید کند.",
            ]
        else:
            lines += [
                f"💳 {card_error}",
                "پرداخت کارت به کارت تا ثبت اطلاعات معتبر غیرفعال است.",
            ]
        return "\n".join(lines)

    def get_link_message(self, user_id: str) -> str:
        return f"🔗 آیدی شما: {user_id}\n\n" "لطفاً این شناسه را به منتقل‌کننده فایل بدهید."

    def get_send_message(self) -> str:
        return (
            "📁 برای ارسال فایل:\n\n"
            "1. فایل خود را اینجا ارسال کنید\n"
            "2. پلتفرم هدف را انتخاب کنید\n"
            "3. منتظر بمانید..."
        )

    def get_about_message(self) -> str:
        return (
            "ℹ️ درباره این ربات\n\n"
            "نام: ربات نویدیا (دستیار هوش مصنوعی دانشجویی)\n"
            "پلتفرم: تلگرام\n"
            "هوش مصنوعی: DeepSeek V3.2 / GLM-4.5\n"
            "نسخه: ۱.۰.۰"
        )

    def get_subscribe_message(self) -> str:
        return (
            "💎 اشتراک‌های پیشرفته\n\n"
            "فعلا فقط نسخه رایگان موجود است. ویژگی‌های پولی به‌زودی اضافه می‌شوند:\n\n"
            "• **Basic** — پاسخ‌های سریع‌تر، تاریخچه طولانی‌تر\n"
            "• **Pro** — دسترسی به مدل‌های پیشرفته‌تر، اولویت در صف\n"
            "• **Yearly** — تخفیف ۲۰٪، پشتیبانی اولویت‌دار\n\n"
            "برای اطلاع از راه‌اندازی: /about"
        )

    @feature_ready(["AI_API_KEY"], "سرویس هوش مصنوعی")
    def handle_ask(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /ask <question> command."""
        # Import here to avoid circular imports at module load time
        from services.ai import AIServiceError
        from services.chat import ChatService

        # Extract the question from the command
        parts = command.split(maxsplit=1)
        if len(parts) < 2:
            # Multi-step flow: arm the state, the next plain message is the
            # question (see handle_pending_text).
            from apps.files.commands import PendingActionStore

            PendingActionStore.set(self.platform_name, user_id, "ask")
            self.send_screen(
                chat_id,
                "✍️ لطفاً سوال خود را در پیام بعدی بنویسید:\nمثال: پایتون چیه؟",
                kb.AI,
            )
            return

        user_question = parts[1].strip()

        # Save user message
        ChatService.append(
            platform=self.platform_name,
            platform_user_id=user_id,
            role="user",
            content=user_question,
        )

        # Get chat history for context
        history = ChatService.get_history(
            platform=self.platform_name,
            platform_user_id=user_id,
            limit=10,
        )

        # Build messages for AI (system + history + current question)
        from services.ai import AIMessage

        messages: list[AIMessage] = [
            AIMessage(
                role="system",
                content=(
                    "You are a helpful AI assistant for students. "
                    "Answer in Persian when the user writes in Persian, "
                    "otherwise answer in English. Be concise and educational."
                ),
            )
        ]
        for msg in history:
            messages.append(AIMessage(role=msg.role, content=msg.content))

        # Call AI through the multi-key gateway (LRU pick + 429 failover;
        # falls back to the env key while no keys are stored). The status line
        # covers the whole wait and is removed in ``finally`` — error paths
        # must not leave it behind either.
        from apps.ai.services import AIQuotaExceeded, AIRateLimited
        from apps.ai.services import chat as gateway_chat

        status_id = self.ai_status_start(chat_id)
        try:
            try:
                response = gateway_chat(
                    messages,
                    user_id=user_id,
                    platform=self.platform_name,
                    feature="ask",
                )
                answer = response.content
            except (AIRateLimited, AIQuotaExceeded) as exc:
                # The throttle/quota refusal is already a clean Persian
                # message — show it as-is, never wrapped in "خطا".
                logger.info("AI guard refused %s:%s", self.platform_name, user_id)
                self.send_message(chat_id, str(exc))
                return
            except AIServiceError as exc:
                logger.error(f"AI service error: {exc}")
                self.send_message(chat_id, f"❌ خطا در ارتباط با هوش مصنوعی: {exc}")
                return

            # Save assistant response
            ChatService.append(
                platform=self.platform_name,
                platform_user_id=user_id,
                role="assistant",
                content=answer,
            )

            # Send answer (split if too long for Bale); the first chunk carries the
            # "reset / back home" glass buttons so the conversation stays navigable.
            max_len = 4000
            chunks = [answer[i : i + max_len] for i in range(0, len(answer), max_len)] or [""]
            self.send_screen(chat_id, chunks[0], kb.AI, markup=kb.ai_answer_ikb())
            for chunk in chunks[1:]:
                self.send_message(chat_id, chunk)
        finally:
            self.ai_status_end(chat_id, status_id)

    @feature_ready(["AI_API_KEY"], "سرویس هوش مصنوعی")
    def handle_summarize(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /summarize [short|detailed|bullets] <text>."""
        from apps.ai_services import AICommandError, ai_error_text, split_for_send, summarize
        from apps.files.commands import PendingActionStore
        from services.chat import ChatService

        parts = command.split(maxsplit=1)
        text = parts[1].strip() if len(parts) > 1 else ""
        style = "short"
        head = text.split(maxsplit=1)[0] if text else ""
        if head in {"short", "detailed", "bullets"}:
            _, _, rest = text.partition(" ")
            style, text = head, rest.strip()
        if not text:
            PendingActionStore.set(self.platform_name, user_id, "summarize")
            self.send_screen(
                chat_id,
                "✍️ متنی که می‌خواهید خلاصه شود را بفرستید:\n"
                "/summarize detailed «متن» برای خلاصه مفصل",
                kb.AI,
            )
            return

        status_id = self.ai_status_start(chat_id)
        try:
            try:
                result = summarize(text, style, user_id=user_id, platform=self.platform_name)
            except AICommandError as exc:
                self.send_message(chat_id, ai_error_text(exc))
                return

            ChatService.append(
                platform=self.platform_name,
                platform_user_id=user_id,
                role="user",
                content=f"[summarize:{style}] {text[:500]}",
            )
            self.send_screen(chat_id, f"📝 خلاصه:\n\n{result}", kb.AI, markup=kb.ai_answer_ikb())
            for chunk in split_for_send(result)[1:]:
                self.send_message(chat_id, chunk)
        finally:
            self.ai_status_end(chat_id, status_id)

    @feature_ready(["AI_API_KEY"], "سرویس هوش مصنوعی")
    def handle_translate(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /translate <lang> <text>."""
        from apps.ai_services import (
            LANGUAGES,
            AICommandError,
            ai_error_text,
            split_for_send,
            translate,
        )

        parts = command.split(maxsplit=2)
        if len(parts) < 3:
            langs = "، ".join(f"{k} ({v})" for k, v in LANGUAGES.items())
            self.send_screen(
                chat_id,
                "ℹ️ نحوه استفاده:\n/translate «زبان» «متن»\n\n"
                f"زبان‌های موجود: {langs}\n"
                "مثال: /translate en پایتون چیه؟",
                kb.AI,
            )
            return
        target, text = parts[1], parts[2].strip()
        status_id = self.ai_status_start(chat_id)
        try:
            try:
                result = translate(text, target, user_id=user_id, platform=self.platform_name)
            except AICommandError as exc:
                self.send_message(chat_id, ai_error_text(exc))
                return
            self.send_screen(chat_id, f"🌐 ترجمه:\n\n{result}", kb.AI, markup=kb.ai_answer_ikb())
            for chunk in split_for_send(result)[1:]:
                self.send_message(chat_id, chunk)
        finally:
            self.ai_status_end(chat_id, status_id)

    def handle_pending_text(self, chat_id: str, user_id: str, text: str) -> bool:
        """Run a pending AI text command (``/summarize`` or ``/ask`` then a message).

        Args:
            chat_id: Chat id.
            user_id: User id.
            text: The message text.

        Returns:
            ``True`` when a pending AI action consumed the message.
        """
        from apps.files.commands import PendingActionStore

        pending = PendingActionStore.get(self.platform_name, user_id)
        if pending is None:
            return False
        action = pending[0]
        if action == "summarize":
            PendingActionStore.pop(self.platform_name, user_id)
            self.handle_summarize(chat_id, user_id, f"/summarize {text}")
            return True
        if action == "ask":
            PendingActionStore.pop(self.platform_name, user_id)
            self.handle_ask(chat_id, user_id, f"/ask {text}")
            return True
        return False

    def handle_reset(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /reset command."""
        from services.chat import ChatService

        deleted = ChatService.clear_history(
            platform=self.platform_name,
            platform_user_id=user_id,
        )
        self.send_screen(
            chat_id,
            f"♻️ تاریخچه چت پاک شد. ({deleted} پیام حذف گردید)",
            kb.HOME,
        )

    def handle_about(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /about command."""
        about_msg = self.get_about_message()
        self.send_screen(chat_id, about_msg, kb.ABOUT)

    def handle_subscribe(self, chat_id: str, user_id: str, command: str = "") -> None:
        """Handle /subscribe [plan_code] [discount_code].

        With ``PAYMENT_MODE=card`` (the default) the user gets the card number and
        sends a receipt; with ``PAYMENT_MODE=bale`` the old wallet flow is used.
        The SuperAdmin's sales window is checked first — while it is closed the
        bot keeps running, it just stops selling.
        """
        from apps.core import bot_settings
        from apps.core.permissions import is_main_admin
        from apps.payments.card import payment_mode

        if not bot_settings.sales_open() and not is_main_admin(user_id, self.platform_name):
            self.send_message(
                chat_id,
                "⏸ فروش در حال حاضر بسته است.\n"
                "به‌زودی دوباره فعال می‌شود؛ برای سوال با پشتیبانی در تماس باشید.",
            )
            return

        if payment_mode() == "card":
            self._subscribe_card(chat_id, user_id, command)
            return
        self._subscribe_wallet(chat_id, user_id, command)

    def _subscribe_card(self, chat_id: str, user_id: str, command: str) -> None:
        """Start a manual card-to-card payment for a plan (with coupon)."""
        from apps.payments.commands import start_card_payment
        from apps.subscriptions.services import SubscriptionService

        parts = command.split()
        if len(parts) < 2:
            self.handle_plans(chat_id, user_id)
            self.send_message(
                chat_id, "برای خرید بنویسید: /subscribe «کد پلن»\nمثال: /subscribe pro"
            )
            return
        plan = SubscriptionService.get_plan(parts[1])
        if plan is None or not plan.is_active:
            self.send_message(chat_id, "❌ چنین پلنی پیدا نشد. /plans را ببینید.")
            return
        if plan.is_free:
            SubscriptionService.activate(
                user_id=user_id, plan=plan, platform=self.platform_name, source="free"
            )
            self.send_message(
                chat_id,
                f"✅ اشتراک «{plan.title}» فعال شد (پلن رایگان).\n" "برای مشاهده: /my_subscription",
            )
            return
        discount_code = parts[2] if len(parts) > 2 else ""
        quote = SubscriptionService.quote(user_id=user_id, plan=plan, discount_code=discount_code)
        if discount_code and not quote.discount_code and not quote.is_exempt:
            self.send_message(chat_id, "⚠️ کد تخفیف معتبر نیست یا منقضی شده است؛ ادامه بدون تخفیف.")
        start_card_payment(self, chat_id, user_id, plan, quote)

    @feature_ready(["BALE_PROVIDER_TOKEN"], "سیستم پرداخت")
    def _subscribe_wallet(self, chat_id: str, user_id: str, command: str = "") -> None:
        """Handle /subscribe via the (disabled by default) Bale Wallet flow."""
        from apps.payments.models import InvoiceStatus
        from apps.payments.services import BalePaymentService
        from apps.subscriptions.services import SubscriptionService

        parts = command.split()
        if len(parts) < 2:
            self.handle_plans(chat_id, user_id)
            self.send_screen(
                chat_id,
                "برای خرید بنویسید: /subscribe «کد پلن»\nمثال: /subscribe pro",
                kb.SUBS,
            )
            return

        plan = SubscriptionService.get_plan(parts[1])
        if plan is None or not plan.is_active:
            self.send_screen(chat_id, "❌ چنین پلنی پیدا نشد. /plans را ببینید.", kb.PLANS)
            return

        discount_code = parts[2] if len(parts) > 2 else ""
        quote = SubscriptionService.quote(user_id=user_id, plan=plan, discount_code=discount_code)
        if discount_code and not quote.discount_code and not quote.is_exempt:
            self.send_message(chat_id, "⚠️ کد تخفیف معتبر نیست یا منقضی شده است؛ ادامه بدون تخفیف.")

        if quote.is_free:
            SubscriptionService.activate(
                user_id=user_id, plan=plan, platform=self.platform_name, source="free"
            )
            reason = "معاف از پرداخت" if quote.is_exempt else "پلن رایگان"
            self.send_screen(
                chat_id,
                f"✅ اشتراک «{plan.title}» فعال شد ({reason}).\n"
                f"مدت: {plan.duration_days} روز\nبرای مشاهده: /my_subscription",
                kb.MY_SUB,
            )
            return

        if BalePaymentService.pending_for(user_id, platform=self.platform_name):
            self.send_screen(
                chat_id,
                "⏳ یک صورتحساب در انتظار پرداخت دارید.\n"
                "لطفاً همان را پرداخت کنید یا کمی بعد دوباره تلاش کنید.",
                kb.SUBS,
            )
            return

        payment = BalePaymentService.create_invoice(
            user_id=user_id,
            plan_code=plan.code,
            title=plan.title[:32],
            description=plan.description or f"خرید اشتراک {plan.title}",
            amount=quote.final_price,
            platform=self.platform_name,
            discount_amount=quote.discount_amount,
            discount_code=quote.discount_code,
        )
        try:
            BalePaymentService.sendInvoice(payment, chat_id=chat_id)
        except Exception as exc:  # network/API issues must not crash the bot
            logger.error("Could not send invoice: %s", exc)
            payment.status = InvoiceStatus.FAILED
            payment.save(update_fields=["status", "updated_at"])
            self.send_message(
                chat_id, "❌ ارسال صورتحساب ممکن نشد. لطفاً کمی بعد دوباره تلاش کنید."
            )
            return

        discount_line = (
            f"\n🎁 تخفیف اعمال‌شده: {quote.discount_amount:,}" if quote.discount_amount else ""
        )
        self.send_screen(
            chat_id,
            f"🧾 صورتحساب «{plan.title}» ارسال شد.\n"
            f"مبلغ قابل پرداخت: {quote.final_price:,} ریال{discount_line}\n\n"
            "پرداخت از طریق کارت‌به‌کارت و تایید مدیر انجام می‌شود.",
            kb.SUBS,
        )


class TelegramCommandHandler(BaleCommandHandler):
    """Telegram handler.

    Telegram's Bot API is wire-compatible with Bale, so the entire Bale handler
    (Persian copy, file tools, AI commands, admin panel, keyboards) is reused
    as-is; only the connector and the platform name differ.
    """

    platform_name = "telegram"

    def __init__(self):
        from apps.platforms.telegram import TelegramConnector

        self.connector = TelegramConnector()


class RubikaCommandHandler(CommandHandler):
    """Persian messages for Rubika platform."""

    platform_name = "rubika"

    def __init__(self):
        from apps.platforms.rubika import RubikaConnector

        self.connector = RubikaConnector()

    def send_message(self, chat_id: str, text: str) -> None:
        """Send message via Rubika."""
        # Rubika doesn't have direct send_message in our connector yet
        # This would require extending RubikaConnector
        logger.warning("send_message not yet implemented for Rubika")

    def handle_ask(self, chat_id: str, user_id: str, question: str) -> None:
        logger.warning("handle_ask not implemented for Rubika")

    def handle_reset(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_reset not implemented for Rubika")

    def handle_about(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_about not implemented for Rubika")

    def handle_subscribe(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_subscribe not implemented for Rubika")


# Command handler registry
_COMMAND_HANDLERS: dict[str, CommandHandler] = {}


def register_command_handler(handler: CommandHandler) -> None:
    """Register a command handler for a platform."""
    _COMMAND_HANDLERS[handler.platform_name] = handler


def get_command_handler(platform: str) -> CommandHandler | None:
    """Get command handler for a platform."""
    if not _COMMAND_HANDLERS:
        # Initialize handlers on first use
        # [DISABLED:BALE] Re-enable: BALE_ENABLED=true
        if platform_enabled("bale"):
            register_command_handler(BaleCommandHandler())
        # Telegram is the primary platform and has its own flag, so enabling it
        # never drags the (still stubbed) Rubika handler in with it.
        if FEATURE_FLAGS.get("TELEGRAM", False):
            register_command_handler(TelegramCommandHandler())
        # [DISABLED:TELEGRAM_RUBIKA] Rubika is not registered while its platform is
        # disabled (avoids requiring its bot token at boot).
        # Re-enable: FEATURE_TELEGRAM_RUBIKA=true
        if FEATURE_FLAGS["TELEGRAM_RUBIKA"]:
            register_command_handler(RubikaCommandHandler())

    return _COMMAND_HANDLERS.get(platform)


def handle_command(platform: str, chat_id: str, user_id: str, command: str) -> bool:
    """
    Handle a bot command for the given platform.

    Returns:
        True if command was handled, False otherwise
    """
    handler = get_command_handler(platform)
    if not handler:
        logger.warning(f"No command handler for platform: {platform}")
        return False

    if command.startswith("/"):
        handler.handle_command(chat_id, user_id, command)
        return True

    return False

"""Bot command handlers registry for platform webhooks."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable

from apps.core.decorators import feature_ready
from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)


class CommandHandler(ABC):
    """Base class for platform-specific command handlers."""

    platform_name: str = ""

    @abstractmethod
    def send_message(self, chat_id: str, text: str) -> None:
        """Send a message to a chat."""
        raise NotImplementedError

    def handle_start(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /start command."""
        welcome_msg = self.get_welcome_message(user_id)
        self.send_message(chat_id, welcome_msg)

    def handle_help(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /help command."""
        help_msg = self.get_help_message()
        self.send_message(chat_id, help_msg)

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
        self.send_message(chat_id, about_msg)

    def handle_subscribe(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /subscribe command - to be implemented by subclasses."""
        raise NotImplementedError

    def get_welcome_message(self, user_id: str) -> str:
        """Override to customize welcome message."""
        return (
            "🎉 Welcome!\n\n"
            "I'm a student AI assistant on Bale.\n\n"
            "📋 Available commands:\n"
            "/help - Show help\n"
            "/ask <question> - Ask the AI\n"
            "/reset - Clear chat history\n"
            "/about - About this bot"
        )

    def get_help_message(self) -> str:
        """Override to customize help message."""
        return (
            "📖 Usage Guide:\n\n"
            "• /start — Welcome message\n"
            "• /help — This help\n"
            "• /ask <question> — Ask the AI a question\n"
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
        msg = f"❌ Unknown command: {command}\n\nType /help for available commands."
        self.send_message(chat_id, msg)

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
        if FEATURE_FLAGS["WALLET"]:
            handlers["/wallet"] = self.handle_wallet
            handlers["/history"] = self.handle_history
            handlers["/deposit"] = self.handle_deposit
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

        handler = handlers.get(command_name)
        if handler:
            try:
                # Pass the full command text so handlers like handle_ask can parse arguments
                handler(chat_id, user_id, command)
            except Exception as e:
                logger.error(f"Error handling command {command_name}: {str(e)}")
                self.send_message(
                    chat_id, "⚠️ خطایی رخ داد. لطفاً دوباره تلاش کنید یا /status بزنید."
                )
        else:
            self.handle_unknown_command(chat_id, user_id, command_name)

    def handle_status(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /status — report active / under-development / disabled features."""
        from apps.core.feature_status import status_lines

        self.send_message(chat_id, "\n".join(status_lines()))

    def handle_wallet(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /wallet — show the user's wallet balance."""
        from apps.wallet.services import WalletService

        wallet = WalletService.get_wallet(user_id=user_id, platform=self.platform_name)
        self.send_message(
            chat_id,
            f"👛 کیف پول شما\n\n"
            f"موجودی: {wallet.formatted_balance}\n"
            f"شماره کیف پول: {wallet.pk}\n\n"
            f"برای مشاهده تراکنش‌ها: /history\n"
            f"برای شارژ کیف پول با مدیر تماس بگیرید.",
        )

    def handle_history(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /history — show the last wallet transactions."""
        from apps.wallet.services import WalletService

        rows = WalletService.history(user_id=user_id, platform=self.platform_name, limit=10)
        if not rows:
            self.send_message(chat_id, "📄 هنوز هیچ تراکنشی در کیف پول شما ثبت نشده است.")
            return
        lines = ["📄 آخرین تراکنش‌های کیف پول شما:", ""]
        for row in rows:
            sign = "➕" if row.amount >= 0 else "➖"
            lines.append(
                f"{sign} {abs(row.amount):,} — {row.get_type_display()}\n"
                f"   {row.description or '—'}\n"
                f"   موجودی پس از تراکنش: {row.balance_after:,}"
            )
        self.send_message(chat_id, "\n\n".join(lines))

    def handle_deposit(self, chat_id: str, user_id: str, command: str) -> None:
        """Handle /deposit <user_id> <amount> [description] — admin only."""
        from apps.core.permissions import ensure_permission
        from apps.wallet.services import WalletError, WalletService

        args = command.split()
        if len(args) < 3:
            self.send_message(
                chat_id,
                "ℹ️ نحوه استفاده:\n/deposit <شناسه کاربر> <مبلغ> [توضیح]\n\n"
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
        """Send message via Bale."""
        self.connector.send_message(chat_id, text)

    def get_welcome_message(self, user_id: str) -> str:
        return (
            "🎉 خوش‌آمدید!\n\n"
            "من دستیار هوش مصنوعی دانشجویی در بله هستم.\n\n"
            "📋 دستورات موجود:\n"
            "/help - نمایش راهنما\n"
            "/ask <سوال> - پرسش از هوش مصنوعی\n"
            "/reset - پاک کردن تاریخچه چت\n"
            "/about - درباره ربات\n"
            "/status - وضعیت سرویس‌ها\n"
            "/subscribe - اشتراک‌های پیشرفته"
        )

    def get_help_message(self) -> str:
        return (
            "📖 راهنمای استفاده:\n\n"
            "• /start — پیام خوش‌آمدگویی\n"
            "• /help — این راهنما\n"
            "• /ask <سوال> — پرسش از هوش مصنوعی\n"
            "• /reset — پاک کردن تاریخچه چت شما\n"
            "• /about — اطلاعات ربات\n"
            "• /status — وضعیت سرویس‌ها (فعال / در حال توسعه / غیرفعال)\n"
            "• /subscribe — اشتراک‌های پیشرفته\n\n"
            "👛 کیف پول (بدون نیاز به اینترنت):\n"
            "• /wallet — موجودی کیف پول\n"
            "• /history — آخرین تراکنش‌ها\n\n"
            "برای کمک بیشتر: /start"
        )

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
            "پلتفرم: بله مسنجر\n"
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
        from services.ai import AIService, AIServiceError
        from services.chat import ChatService

        # Extract the question from the command
        parts = command.split(maxsplit=1)
        if len(parts) < 2:
            self.send_message(
                chat_id, "❌ لطفاً سوال خود را بعد از /ask بنویسید.\nمثال: /ask پایتون چیه؟"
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

        # Call AI
        try:
            ai_service = AIService()
            response = ai_service.chat(messages)
            answer = response.content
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

        # Send answer (split if too long for Bale)
        max_len = 4000
        for i in range(0, len(answer), max_len):
            self.send_message(chat_id, answer[i : i + max_len])

    def handle_reset(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /reset command."""
        from services.chat import ChatService

        deleted = ChatService.clear_history(
            platform=self.platform_name,
            platform_user_id=user_id,
        )
        self.send_message(chat_id, f"♻️ تاریخچه چت پاک شد. ({deleted} پیام حذف گردید)")

    def handle_about(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /about command."""
        about_msg = self.get_about_message()
        self.send_message(chat_id, about_msg)

    @feature_ready(["BALE_PROVIDER_TOKEN"], "سیستم پرداخت")
    def handle_subscribe(self, chat_id: str, user_id: str, _command: str = "") -> None:
        """Handle /subscribe command."""
        self.send_message(chat_id, self.get_subscribe_message())


class TelegramCommandHandler(CommandHandler):
    """English messages for Telegram platform."""

    platform_name = "telegram"

    def __init__(self):
        from apps.platforms.telegram import TelegramConnector

        self.connector = TelegramConnector()

    def send_message(self, chat_id: str, text: str) -> None:
        """Send message via Telegram."""
        # Telegram doesn't have direct send_message in our connector yet
        # This would require extending TelegramConnector
        logger.warning("send_message not yet implemented for Telegram")

    def handle_ask(self, chat_id: str, user_id: str, question: str) -> None:
        logger.warning("handle_ask not implemented for Telegram")

    def handle_reset(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_reset not implemented for Telegram")

    def handle_about(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_about not implemented for Telegram")

    def handle_subscribe(self, chat_id: str, user_id: str, _command: str = "") -> None:
        logger.warning("handle_subscribe not implemented for Telegram")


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
        register_command_handler(BaleCommandHandler())
        # [DISABLED:TELEGRAM_RUBIKA] Telegram/Rubika handlers are not registered while
        # their platforms are disabled (avoids requiring their bot tokens at boot).
        # Re-enable: FEATURE_TELEGRAM_RUBIKA=true
        if FEATURE_FLAGS["TELEGRAM_RUBIKA"]:
            register_command_handler(TelegramCommandHandler())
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

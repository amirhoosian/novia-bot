"""Bot command handlers registry for platform webhooks."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable

from config.feature_flags import FEATURE_FLAGS

logger = logging.getLogger(__name__)


class CommandHandler(ABC):
    """Base class for platform-specific command handlers."""

    platform_name: str = ""

    @abstractmethod
    def send_message(self, chat_id: str, text: str) -> None:
        """Send a message to a chat."""
        raise NotImplementedError

    def handle_start(self, chat_id: str, user_id: str) -> None:
        """Handle /start command."""
        welcome_msg = self.get_welcome_message(user_id)
        self.send_message(chat_id, welcome_msg)

    def handle_help(self, chat_id: str, user_id: str) -> None:
        """Handle /help command."""
        help_msg = self.get_help_message()
        self.send_message(chat_id, help_msg)

    def handle_link(self, chat_id: str, user_id: str) -> None:
        """Handle /link command."""
        link_msg = self.get_link_message(user_id)
        self.send_message(chat_id, link_msg)

    def handle_send(self, chat_id: str, user_id: str) -> None:
        """Handle /send command."""
        send_msg = self.get_send_message()
        self.send_message(chat_id, send_msg)

    def get_welcome_message(self, user_id: str) -> str:
        """Override to customize welcome message."""
        return (
            "🎉 Welcome!\n\n"
            "I'm a file transfer bot that can relay files between messaging platforms.\n\n"
            "📋 Available commands:\n"
            "/help - Show help\n"
            "/link - Link your account\n"
            "/send - Send a file"
        )

    def get_help_message(self) -> str:
        """Override to customize help message."""
        return (
            "📖 Usage Guide:\n\n"
            "1️⃣ Link your account: /link\n"
            "2️⃣ Send a file\n"
            "3️⃣ Choose target platform\n\n"
            "For more help: /start"
        )

    def get_link_message(self, user_id: str) -> str:
        """Override to customize link message."""
        return f"🔗 Your ID: {user_id}\n\n" "Share this ID to link your account."

    def get_send_message(self) -> str:
        """Override to customize send message."""
        return (
            "📁 To send a file:\n\n"
            "1. Send your file here\n"
            "2. Choose target platform\n"
            "3. Wait for completion..."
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
        command = command.strip().lower()

        handlers: dict[str, Callable] = {
            "/start": self.handle_start,
            "/help": self.handle_help,
        }
        # [DISABLED:MULTI_PLATFORM_LINK] /link belongs to the account-linking flow.
        # Re-enable: FEATURE_MULTI_PLATFORM_LINK=true
        if FEATURE_FLAGS["MULTI_PLATFORM_LINK"]:
            handlers["/link"] = self.handle_link
        # [DISABLED:FILE_TRANSFER] /send explains the file-transfer flow.
        # Re-enable: FEATURE_FILE_TRANSFER=true
        if FEATURE_FLAGS["FILE_TRANSFER"]:
            handlers["/send"] = self.handle_send

        handler = handlers.get(command)
        if handler:
            try:
                handler(chat_id, user_id)
            except Exception as e:
                logger.error(f"Error handling command {command}: {str(e)}")
        else:
            self.handle_unknown_command(chat_id, user_id, command)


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
            "من یک ربات انتقال فایل هستم که می‌توانم فایل‌ها را بین Telegram، Bale و Rubika منتقل کنم.\n\n"
            "📋 دستورات موجود:\n"
            "/help - نمایش راهنما\n"
            "/link - لینک کردن حساب شما\n"
            "/send - ارسال فایل\n"
        )

    def get_help_message(self) -> str:
        return (
            "📖 راهنمای استفاده:\n\n"
            "1️⃣ ابتدا حساب خود را لینک کنید: /link\n"
            "2️⃣ سپس فایل را ارسال کنید\n"
            "3️⃣ پلتفرم هدف را انتخاب کنید\n\n"
            "برای کمک بیشتر: /start"
        )

    def get_link_message(self, user_id: str) -> str:
        return f"🔗 آیدی شما: {user_id}\n\n" "لطفاً این شناسه را به منتقل کننده فایل بدهید."

    def get_send_message(self) -> str:
        return (
            "📁 برای ارسال فایل:\n\n"
            "1. فایل خود را اینجا ارسال کنید\n"
            "2. پلتفرم هدف را انتخاب کنید\n"
            "3. منتظر بمانید..."
        )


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

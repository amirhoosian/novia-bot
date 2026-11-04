import logging
import os
from datetime import UTC

from django.http import JsonResponse
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import ExternalIdentity
from config.feature_flags import FEATURE_FLAGS

from .commands import get_command_handler, handle_command
from .models import BridgeTransfer
from .serializers import (
    BridgeTransferSerializer,
    GenericRelaySerializer,
    PlatformWebhookRelaySerializer,
)
from .tasks import process_bridge_transfer
from .utils import check_duplicate_transfer, format_transfer_response

logger = logging.getLogger(__name__)

#: Sent to a banned user instead of running their command.
BANNED_NOTICE = "⛔️ حساب شما توسط مدیر مسدود شده است.\n" "در صورت اعتراض با پشتیبانی تماس بگیرید."


def _is_banned(platform: str, user_id: str) -> bool:
    """Return whether an admin has banned this user.

    Args:
        platform: Platform name (``telegram`` / ``bale``).
        user_id: User id to check.

    Returns:
        ``True`` when the profile is flagged. Any storage failure means
        "not banned": a broken lookup must never lock everybody out.
    """
    try:
        from apps.users.models import UserProfile

        profile = UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()
        return bool(profile and profile.is_banned)
    except Exception:  # pragma: no cover - storage failures fail open
        logger.exception("Ban lookup failed for %s:%s", platform, user_id)
        return False


class HealthCheckAPIView(APIView):
    """Health check endpoint for webhook infrastructure."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Return 200 OK with basic status."""
        return Response(
            {"status": "ok", "service": "nodia-bot", "platform": "bale"}, status=status.HTTP_200_OK
        )


def health_check(request) -> JsonResponse:
    """Minimal health response for tunnel/load-balancer pings (no auth, no DB).

    Pinggy and similar tunnels probe the root path ``/health``; this view answers
    with a plain JSON body so the tunnel keeps the tunnel alive.

    Args:
        request: The incoming request (ignored).

    Returns:
        ``{"status": "ok"}`` with HTTP 200.
    """
    return JsonResponse({"status": "ok"})


# [DISABLED:FILE_TRANSFER] API-triggered relay — routed only when the flag is on
# (see apps/bridge/urls.py). Re-enable: FEATURE_FILE_TRANSFER=true
class GenericRelayAPIView(APIView):
    """Handle file relay requests from authenticated users."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        """Create a new bridge transfer from API request."""
        serializer = GenericRelaySerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)

        # Check for duplicate transfer
        idempotency_key = serializer.validated_data.get("idempotency_key")
        existing = check_duplicate_transfer(request.user, idempotency_key)
        if existing:
            return Response(
                format_transfer_response(existing, duplicate=True), status=status.HTTP_200_OK
            )

        # Create new transfer
        transfer = BridgeTransfer.objects.create(
            user=request.user,
            source_platform=serializer.validated_data["source_platform"],
            target_platform=serializer.validated_data["target_platform"],
            source_file_ref=serializer.validated_data["source_file_ref"],
            target_chat_ref=serializer.validated_data["target_chat_ref"],
            caption=serializer.validated_data.get("caption", ""),
            idempotency_key=idempotency_key,
            trigger_source="api",
        )
        process_bridge_transfer.delay(transfer.id)

        return Response(
            format_transfer_response(transfer, queued=True), status=status.HTTP_202_ACCEPTED
        )


# [DISABLED:FILE_LOG] Transfer history endpoint — routed only when FILE_TRANSFER is on.
# Re-enable: FEATURE_FILE_LOG=true (router also needs FEATURE_FILE_TRANSFER=true)
class BridgeTransferListAPIView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BridgeTransferSerializer

    def get_queryset(self):
        return BridgeTransfer.objects.filter(user=self.request.user).order_by("-created_at")


class BasePlatformWebhookAPIView(APIView):
    """Base class for platform webhook handlers."""

    permission_classes = [permissions.AllowAny]
    source_platform = ""
    secret_env_name = ""
    #: WSGI-style header name carrying the shared secret.
    secret_header = "HTTP_X_WEBHOOK_SECRET"

    def _is_authorized(self, request) -> bool:
        """Verify webhook secret."""
        expected = os.getenv(self.secret_env_name, "").strip()
        if not expected:
            return True
        incoming = request.META.get(self.secret_header, "").strip()
        return incoming == expected

    def _handle_webhook_text(self, request, chat_id: str, user_id: str, text: str, sender=None):
        """
        Handle text content from webhook (commands, admin menu buttons).
        Override in subclasses to add platform-specific behavior.

        Args:
            request: The webhook request (unused here, kept for subclasses).
            chat_id: Chat the text arrived in.
            user_id: Sender id.
            text: The message body.
            sender: The platform's ``from`` object, used to name support
                tickets (``username`` / ``first_name``).
        """
        if text and text.startswith("/"):
            return handle_command(self.source_platform, chat_id, user_id, text)
        # A pending owner prompt armed by the inline admin panel (the AI key,
        # a CRM user id or the log channel id typed right after the button).
        if FEATURE_FLAGS["ADMIN_INLINE"] and text:
            from apps.adminpanel import panel

            if panel.consume_prompt(
                platform=self.source_platform, chat_id=chat_id, user_id=user_id, text=text
            ):
                return True

        # A pending prompt armed by the regular admin panel (for regular admins).
        if FEATURE_FLAGS["ADMIN_PANEL"] and text:
            from apps.adminpanel.admin_panel import handle_text
            from apps.bridge.commands import get_command_handler

            handler = get_command_handler(self.source_platform)
            if handler is not None:
                if handle_text(handler, chat_id=chat_id, user_id=user_id, text=text):
                    return True
        # Support is a pending state: the *next* message is the ticket or the
        # admin's answer, so it must be matched before any menu label.
        if FEATURE_FLAGS["SUPPORT"] and text:
            from apps.support.commands import handle_support_text

            handler = get_command_handler(self.source_platform)
            if handler is not None and handle_support_text(
                handler,
                chat_id,
                user_id,
                text,
                username=str((sender or {}).get("username") or ""),
                first_name=str((sender or {}).get("first_name") or ""),
            ):
                return True
        # Zero-clutter policy: a reply-keyboard press deletes the inline panel
        # alive in this chat before the new interface is sent (the id lives in
        # bridge.UIState, so every gunicorn worker sees it). Runs after the
        # pending states — they recognise navigation and let labels through.
        if FEATURE_FLAGS["PANEL_LIFECYCLE"] and text:
            from apps.bridge.menu import is_reply_key_label
            from apps.bridge.uistate import retire_active

            if is_reply_key_label(text):
                retire_active(self.source_platform, chat_id, user_id=user_id)
        # Admin menu reply-keyboard labels are plain text, not commands.
        if FEATURE_FLAGS["ADMIN_PANEL"] and text:
            handler = get_command_handler(self.source_platform)
            if handler is not None and handler.handle_admin_menu_text(chat_id, user_id, text):
                return True
        # The hard main menu (🏠 / 📚 / 📩 ...) is plain text too.
        if text:
            from apps.bridge.menu import handle_main_menu_text

            handler = get_command_handler(self.source_platform)
            if handler is not None and handle_main_menu_text(handler, chat_id, user_id, text):
                return True
        # A pending AI text command (e.g. "/summarize" then a message).
        if FEATURE_FLAGS["AI_ASK"] and text:
            handler = get_command_handler(self.source_platform)
            if handler is not None and handler.handle_pending_text(chat_id, user_id, text):
                return True
        # A pending offline text action (e.g. "/upper" then a message).
        if FEATURE_FLAGS["FILES"] and text:
            from apps.files.commands import handle_menu_label, handle_plain_text

            handler = get_command_handler(self.source_platform)
            if handler is not None:
                # Menu labels are plain Persian text ("📄 استخراج متن"), not
                # commands: tapping one must arm the tool, not go unanswered.
                if handle_menu_label(handler, chat_id, user_id, text):
                    return True
                if handle_plain_text(handler, chat_id, user_id, text):
                    return True
        return False

    @staticmethod
    def _extract_sender(data: dict) -> tuple[str, str]:
        """Return ``(chat_id, user_id)`` even when the message carries no text.

        Document/photo updates have no ``text`` field, but the pending file
        action is keyed by user id, so it must still be resolved.

        Args:
            data: Raw webhook JSON body.

        Returns:
            The chat id and sender id (empty strings when absent).
        """
        message = data.get("message") or {}
        if not isinstance(message, dict):
            return "", ""
        chat = message.get("chat") or {}
        sender = message.get("from") or message.get("sender") or {}
        return (
            str(chat.get("id") or ""),
            str(sender.get("id") or ""),
        )

    def _record_sender(self, data: dict) -> None:
        """Store who sent this update so the admin panel can show a name.

        Silently ignores updates without a usable sender (channel posts, etc.).

        Args:
            data: Raw webhook JSON body.
        """
        message = data.get("message") or data.get("edited_message") or {}
        if isinstance(message, dict):
            sender = message.get("from") or message.get("sender")
        else:
            sender = None
        try:
            from datetime import datetime

            from apps.users.services import upsert_from_update

            raw = message.get("date") if isinstance(message, dict) else None
            when = datetime.fromtimestamp(raw, tz=UTC) if raw else None
            upsert_from_update(sender, platform=self.source_platform, when=when)
        except Exception:  # pragma: no cover - never break a webhook on bookkeeping
            logger.debug("Could not record sender", exc_info=True)

    def _sender_of(self, data: dict) -> dict:
        """Return the ``from`` object of an update, or an empty dict.

        Used to name a support ticket after the person who wrote it.

        Args:
            data: Raw webhook JSON body.

        Returns:
            The sender object (``username`` / ``first_name`` / ...).
        """
        message = data.get("message") or data.get("edited_message") or {}
        sender = message.get("from") or message.get("sender") if isinstance(message, dict) else None
        return sender if isinstance(sender, dict) else {}

    def _handle_document(self, data: dict, chat_id: str, user_id: str) -> bool:
        """Run a pending offline file action on an uploaded document or photo.

        Args:
            data: Raw webhook JSON body.
            chat_id: Chat id.
            user_id: Sender id.

        Returns:
            ``True`` when an upload was processed.
        """
        message = data.get("message") or {}
        document = message.get("document") or message.get("photo")
        if isinstance(document, list):
            # Telegram reports a photo as a list of sizes; the last is the largest.
            document = document[-1] if document else None
        if not isinstance(document, dict):
            return False
        if message.get("photo") and not document.get("mime_type"):
            # Photo items carry no name/mime, and every tool dispatches on both.
            document = {
                **document,
                "file_name": str(document.get("file_name") or "photo.jpg"),
                "mime_type": "image/jpeg",
            }
        handler = get_command_handler(self.source_platform)
        if handler is None:
            return False
        # Receipts are payments, not files: they are handled even while the
        # file-tools flag is off (a wallet top-up must never depend on it).
        from apps.payments.commands import PendingPlan, handle_receipt
        from apps.payments.topup import PendingTopUp, TopUpError, TopUpService

        # A wallet top-up receipt outranks a plan receipt: the user was told
        # "send the photo", and that photo must not land in the file tools.
        pending_topup = PendingTopUp.get(self.source_platform, user_id)
        if pending_topup is not None:
            try:
                from apps.payments.topup import MAX_RECEIPT_BYTES
                from apps.platforms.registry import get_connector

                file_ref = str(document.get("file_id") or document.get("id") or "").strip()
                if not file_ref:
                    handler.send_message(
                        chat_id, "❌ شناسه فایل رسید دریافت نشد؛ دوباره ارسال کنید."
                    )
                    return True
                try:
                    declared_size = int(document.get("file_size") or 0)
                except (TypeError, ValueError):
                    declared_size = 0
                if declared_size > MAX_RECEIPT_BYTES:
                    handler.send_message(
                        chat_id,
                        "❌ حجم تصویر رسید بیش از حد مجاز است.\nلطفاً تصویر کوچک‌تری بفرستید.",
                    )
                    return True
                connector = get_connector(self.source_platform)
                if self.source_platform == "telegram":
                    platform_file = connector.download_file(file_ref, max_bytes=MAX_RECEIPT_BYTES)
                else:
                    platform_file = connector.download_file(file_ref)
                TopUpService.attach_receipt(
                    topup_id=pending_topup,
                    user_id=user_id,
                    filename=platform_file.filename or "receipt.jpg",
                    data=platform_file.content,
                    platform=self.source_platform,
                    mime_type=str(document.get("mime_type") or ""),
                )
                PendingTopUp.pop(self.source_platform, user_id)
            except TopUpError as exc:
                handler.send_message(chat_id, f"❌ {exc}")
            except Exception:
                logger.exception("Could not read the top-up receipt upload")
                handler.send_message(
                    chat_id,
                    "⚠️ دریافت رسید انجام نشد؛ لطفاً همان رسید را دوباره ارسال کنید.",
                )
            return True

        if PendingPlan.get(self.source_platform, user_id) is not None:
            try:
                from apps.platforms.registry import get_connector

                file_ref = str(document.get("file_id") or document.get("id") or "").strip()
                if not file_ref:
                    handler.send_message(
                        chat_id, "❌ شناسه فایل رسید دریافت نشد؛ دوباره ارسال کنید."
                    )
                    return True
                platform_file = get_connector(self.source_platform).download_file(file_ref)
                return handle_receipt(
                    handler,
                    chat_id,
                    user_id,
                    image=platform_file.content,
                    filename=platform_file.filename or "receipt.jpg",
                    mime_type=platform_file.mime_type,
                )
            except Exception:
                logger.exception("Could not read the receipt upload")
                handler.send_message(
                    chat_id,
                    "⚠️ دریافت رسید انجام نشد؛ لطفاً همان رسید را دوباره ارسال کنید.",
                )
                return True

        if not FEATURE_FLAGS["FILES"]:
            return False
        from apps.files.commands import handle_document

        return handle_document(
            handler,
            chat_id,
            user_id,
            document,
            caption=str(message.get("caption") or ""),
            message_id=str(message.get("message_id") or ""),
        )

    def _handle_pre_checkout(self, data: dict) -> bool:
        """Answer a ``pre_checkout_query`` update (Bale allows 10 seconds).

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``True`` when the update was a pre-checkout query.
        """
        query = data.get("pre_checkout_query")
        if not isinstance(query, dict):
            return False
        from apps.payments.services import BalePaymentService

        BalePaymentService.answerPreCheckoutQuery(
            pre_checkout_query_id=str(query.get("id", "")),
            invoice_payload=str(query.get("invoice_payload", "")),
            total_amount=int(query.get("total_amount", 0) or 0),
        )
        return True

    def _handle_successful_payment(self, data: dict, chat_id: str, user_id: str) -> bool:
        """Activate the subscription after a successful payment.

        Args:
            data: Raw webhook JSON body.
            chat_id: Chat id to notify.
            user_id: Fallback payer id (the update payload is authoritative).

        Returns:
            ``True`` when the update was a successful payment.
        """
        # Bale may nest the payment under ``message`` or send it at the top level.
        payment_update = data.get("successful_payment")
        if not isinstance(payment_update, dict):
            message = data.get("message")
            if isinstance(message, dict):
                payment_update = message.get("successful_payment")
        if not isinstance(payment_update, dict):
            return False
        from apps.payments.services import BalePaymentService, PaymentError
        from apps.subscriptions.services import SubscriptionService

        try:
            payment, info = BalePaymentService.successful_payment(payment_update)
        except PaymentError:
            return True
        if payment is None:
            return True
        target = chat_id or payment.user_id
        if info.get("duplicate"):
            self._notify(
                self.source_platform,
                target,
                "ℹ️ این پرداخت قبلاً ثبت شده بود؛ اشتراک شما فعال است.",
            )
            return True
        SubscriptionService.activate_from_payment(payment)
        self._notify(
            self.source_platform,
            target,
            "✅ پرداخت با موفقیت انجام شد و اشتراک شما فعال شد.\n"
            "برای مشاهده وضعیت: /my_subscription",
        )
        return True

    def _handle_callback_query(self, data: dict) -> bool:
        """Route an inline-keyboard press to the callback registry.

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``True`` when the update was a callback query.
        """
        callback = data.get("callback_query")
        if not isinstance(callback, dict):
            return False
        # Registers apanel: — the operational Admin panel (idempotent).
        from apps.adminpanel import admin_panel as _admin_panel  # noqa: F401
        from apps.adminpanel import callbacks as _admin_callbacks  # noqa: F401

        # Registers filetool: — the buttons of the file-first flow (idempotent).
        from apps.files import callbacks as _file_callbacks  # noqa: F401

        # Registers pay:/top: — the card-to-card decision buttons (idempotent).
        from apps.payments import callbacks as _payment_callbacks  # noqa: F401

        # Registers sup: — the support ticket buttons (idempotent).
        from apps.support import callbacks as _support_callbacks  # noqa: F401

        # Importing the nav module registers the nav:/act: handlers (idempotent).
        # Registers user: — the dashboards + the universal ❌ بستن (idempotent).
        from . import dashboard as _dashboard  # noqa: F401
        from . import join_gate as _join_gate  # noqa: F401
        from . import nav as _nav  # noqa: F401
        from .callbacks import dispatch_callback

        raw_message = callback.get("message")
        message: dict = raw_message if isinstance(raw_message, dict) else {}
        raw_chat = message.get("chat")
        chat: dict = raw_chat if isinstance(raw_chat, dict) else {}
        dispatch_callback(
            platform=self.source_platform,
            callback_data=str(callback.get("data", "")),
            callback_query_id=str(callback.get("id", "")),
            user_id=str((callback.get("from") or {}).get("id", "")),
            chat_id=str(chat.get("id", "")),
            message_id=str(message.get("message_id", "")),
        )
        return True

    @staticmethod
    def _extract_forward_chat(message: dict) -> tuple[str, str]:
        """Return ``(chat_id, title)`` when the message is a forwarded post.

        Both shapes are read: Bot API ≥ 7 ``forward_origin`` (with its
        ``type`` discriminator) and the legacy ``forward_from_chat`` fields.

        Args:
            message: The raw ``message`` object of an update.

        Returns:
            ``(origin chat id, origin title)``; both empty when the message
            was not forwarded from a channel/group (a forwarded private
            message never configures the log channel).
        """
        origin = message.get("forward_origin")
        if isinstance(origin, dict) and origin.get("type") in ("channel", "group", "supergroup"):
            raw_chat = origin.get("chat")
            if isinstance(raw_chat, dict) and raw_chat.get("id") not in (None, ""):
                return str(raw_chat["id"]), str(
                    raw_chat.get("title") or raw_chat.get("username") or ""
                )
        legacy = message.get("forward_from_chat")
        if isinstance(legacy, dict) and legacy.get("type") in ("channel", "group", "supergroup"):
            if legacy.get("id") not in (None, ""):
                return str(legacy["id"]), str(legacy.get("title") or legacy.get("username") or "")
        return "", ""

    def _handle_channel_forward(self, data: dict) -> bool:
        """Set and enable the log channel from an owner's forwarded post.

        The owner forwards any message from the target channel to the bot;
        the origin chat id becomes the configured ``channel_id`` **and**
        ``ENABLE_CHANNEL_LOGS`` is switched on in the same write (the DB
        section wins over the env var, so dispatching starts immediately —
        no second trip through the panel is needed).  An audit row explains
        who did it and why (a forward carries no typed reason, so the reason
        is recorded as this automatic one).

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``True`` when the update was an admin's forward and was handled
            (answered with a confirmation).
        """
        # [DISABLED:LOGS] forwarded-channel setup belongs to the event log
        # feature; re-enable with FEATURE_LOGS=true.
        from config.feature_flags import FEATURE_FLAGS

        if not FEATURE_FLAGS["LOGS"]:
            return False
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        if not message:
            return False
        channel_id, title = self._extract_forward_chat(message)
        if not channel_id:
            return False
        sender = message.get("from")
        if not isinstance(sender, dict):
            return False
        user_id = str(sender.get("id") or "")
        from apps.core.permissions import is_main_admin

        if not user_id or not is_main_admin(user_id, self.source_platform):
            return False

        from apps.adminpanel.restrictions import audit
        from apps.core.system_config import ConfigError
        from apps.logs import channel

        chat_id = str((message.get("chat") or {}).get("id") or user_id)
        try:
            merged = channel.set_settings(
                {"channel_id": channel_id, "enabled": True}, updated_by=user_id
            )
        except ConfigError:  # pragma: no cover - the regex accepts real ids
            self._notify(self.source_platform, chat_id, "❌ شناسه کانال قابل ثبت نیست.")
            return True
        audit(
            notify=True,
            admin_id=user_id,
            platform=self.source_platform,
            action="logs_cfg",
            target_id=channel_id,
            reason="ثبت خودکار با فوروارد پیام کانال",
            detail={"via": "forward", "title": title, "enabled": bool(merged.get("enabled"))},
        )
        state = "روشن 🟢" if merged.get("enabled") else "خاموش — از پیکربندی پنل روشن کنید"
        self._notify(
            self.source_platform,
            chat_id,
            "✅ کانال لاگ ثبت و فعال شد:\n"
            f"شناسه: {channel_id}\n"
            f"عنوان: {title or '—'}\n"
            f"ارسال گزارشات: {state}",
        )
        return True

    @staticmethod
    def _update_actor(data: dict) -> tuple[str, str]:
        """Return ``(chat_id, user_id)`` for the gates of an incoming update.

        Both shapes the webhook sees are covered: a text/document message and
        an inline-button press (``callback_query``).

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``(chat_id, user_id)``; both empty when the update has no actor.
        """
        callback = data.get("callback_query")
        if isinstance(callback, dict):
            user_id = str((callback.get("from") or {}).get("id", "") or "")
            message = callback.get("message") if isinstance(callback.get("message"), dict) else {}
            chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
            return str(chat.get("id") or user_id), user_id
        extracted = BasePlatformWebhookAPIView._extract_update_text(data)
        if extracted:
            return extracted[0], extracted[1]
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        sender = message.get("from") if isinstance(message.get("from"), dict) else {}
        user_id = str(sender.get("id", "") or "")
        return user_id, user_id

    def _gate_update(self, data: dict) -> str:
        """Return the gate name when this update must not be dispatched.

        Two gates protect the bot, and both answer with a single message:

        * the SuperAdmin's **global maintenance kill switch**
          (:mod:`apps.core.bot_settings`) — everything stops but the notice;
        * a **banned user** — their updates are acknowledged and dropped, so a
          ban actually means something.

        Payment confirmations always pass: money must never be swallowed by a
        maintenance window, and the owner is never gated out of their bot.

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``""`` when the update may continue, otherwise ``maintenance`` or
            ``banned``.
        """
        if data.get("pre_checkout_query") or data.get("successful_payment"):
            return ""
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        if message.get("successful_payment"):
            return ""
        chat_id, user_id = self._update_actor(data)
        if not user_id:
            return ""
        from apps.core import bot_settings
        from apps.core.permissions import is_main_admin

        if is_main_admin(user_id, self.source_platform):
            return ""
        if bot_settings.maintenance_enabled():
            self._notify(self.source_platform, chat_id, bot_settings.maintenance_message())
            return "maintenance"
        if _is_banned(self.source_platform, user_id):
            self._notify(self.source_platform, chat_id, BANNED_NOTICE)
            return "banned"
        # Mandatory channel membership: verified server-side, never on the
        # client's word (see apps.bridge.join_gate).
        from . import join_gate

        if join_gate.enabled() and join_gate.missing_channel(self.source_platform, user_id):
            join_gate.send_gate(self.source_platform, chat_id)
            return "force_join"
        return ""

    @staticmethod
    def _notify(platform: str, chat_id: str, text: str) -> None:
        """Send a message through the platform connector, swallowing errors.

        Args:
            platform: Platform name.
            chat_id: Target chat id.
            text: Message text.
        """
        try:
            handler = get_command_handler(platform)
            if handler is not None:
                handler.send_message(chat_id, text)
        except Exception:  # pragma: no cover - network errors must not break the webhook
            logger.exception("Could not deliver notification to %s", chat_id)

    @staticmethod
    def _extract_update_text(data: dict) -> tuple[str, str, str] | None:
        """Extract ``(chat_id, user_id, text)`` from a platform ``Update`` payload.

        Uses the Telegram-shaped update that Bale also sends
        (``message.text`` / ``message.chat.id`` / ``message.from.id``).

        Args:
            data: Raw webhook JSON body.

        Returns:
            A ``(chat_id, user_id, text)`` tuple, or ``None`` when the payload carries
            no usable text message.
        """
        message = data.get("message") or data.get("edited_message")
        if not isinstance(message, dict):
            return None
        text = message.get("text") or message.get("caption")
        chat = message.get("chat") or {}
        sender = message.get("from") or message.get("sender") or {}
        chat_id = chat.get("id")
        user_id = sender.get("id")
        if not text or chat_id is None or user_id is None:
            return None
        return str(chat_id), str(user_id), str(text)

    def post(self, request, *args, **kwargs):
        """Process a webhook event (the safety net lives in :meth:`_post`)."""
        return self._post(request, *args, **kwargs)

    def _post(self, request, *args, **kwargs):
        """Dispatch one update behind the safety net.

        Every platform subclass routes through here (their ``post`` only adds
        the enabled/disabled gate), so an internal explosion always answers
        ``200`` — the platform must never retry a message we already broke on
        — and the failure is persisted by the error monitor first.

        With ``WEBHOOK_STRICT`` **on** the answer instead follows the *kind*
        of failure (see :meth:`_strict_response`): a malformed payload answers
        ``400`` (a retry cannot fix it), a transient DB/service timeout answers
        ``503`` (the platform retries and the message is not lost), and
        anything else still answers ``200`` so a bug can never spin the
        platform's retry loop.

        Args:
            request: The incoming webhook request.

        Returns:
            The inner dispatch response, or the acknowledged error body.
        """
        try:
            return self._dispatch(request, *args, **kwargs)
        except Exception as exc:  # pragma: no cover - safety net
            logger.exception("Webhook handling failed")
            from apps.core.errors import record_error

            record_error(
                source="webhook",
                endpoint=str(getattr(request, "path", "/api/v1/bridge/webhooks/")),
                exc=exc,
                platform=self.source_platform,
                context={"method": str(getattr(request, "method", "POST"))},
            )
            if FEATURE_FLAGS["WEBHOOK_STRICT"]:
                return self._strict_response(exc)
            return Response({"ok": True, "error": "handled"}, status=status.HTTP_200_OK)

    def _strict_response(self, exc: Exception) -> Response:
        """Translate one webhook exception into its strict HTTP answer.

        Args:
            exc: The exception :meth:`_dispatch` raised.

        Returns:
            ``400`` for a client error (bad JSON/signature/validation — a
            retry would fail the same way), ``503`` for a transient
            DB/service timeout (the platform **must** retry) and ``200`` for
            anything else (already recorded by :func:`record_error`).
        """
        from apps.core.errors import classify_webhook_error

        kind = classify_webhook_error(exc)
        if kind == "client":
            return Response(
                {"ok": False, "error": "bad_request", "detail": str(exc)[:500]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if kind == "transient":
            return Response(
                {"ok": False, "error": "transient", "retry": True},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
                headers={"Retry-After": "5"},
            )
        return Response({"ok": True, "error": "handled"}, status=status.HTTP_200_OK)

    def _throttle(self, data: dict):
        """Apply the per-user sliding window to this update (flag on only).

        Payments are never throttled — money must not be dropped by a rate
        limit, exactly like it is never dropped by the maintenance gate.

        Args:
            data: Raw webhook JSON body.

        Returns:
            ``None`` when the update may proceed, otherwise the ``429``
            response carrying the Persian notice (also sent to the user's
            private message, once per cooldown window).
        """
        from apps.core import ratelimit

        if data.get("pre_checkout_query") or data.get("successful_payment"):
            return None
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        if message.get("successful_payment"):
            return None
        chat_id, user_id = self._update_actor(data)
        if not user_id:
            return None
        key = ratelimit.key_for(self.source_platform, user_id)
        decision = ratelimit.check("webhook", key)
        if decision.allowed:
            return None
        if ratelimit.notice_due("webhook", key):
            self._notify(self.source_platform, chat_id or user_id, ratelimit.NOTICE)
        logger.warning("Rate limited %s update from %s", self.source_platform, user_id)
        return Response(
            {
                "ok": False,
                "event": "rate_limited",
                "detail": ratelimit.NOTICE,
                "retry_after": int(decision.retry_after),
            },
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(int(decision.retry_after))},
        )

    def _dispatch(self, request, *args, **kwargs):
        """Handle one authorised webhook update (may raise; see :meth:`_post`)."""
        if not self._is_authorized(request):
            return Response(
                {"detail": "Unauthorized webhook request."}, status=status.HTTP_401_UNAUTHORIZED
            )

        data = request.data if isinstance(request.data, dict) else {}
        gate = self._gate_update(data)
        if gate:
            return Response({"ok": True, "event": gate}, status=status.HTTP_200_OK)

        throttled = self._throttle(data)
        if throttled is not None:
            return throttled

        # An admin forwarding a post out of the target channel configures the
        # log channel in one gesture — handled before any text routing, so a
        # forwarded caption can never be mistaken for a command.
        if self._handle_channel_forward(data):
            return Response({"ok": True, "event": "channel_forward"}, status=200)

        # [DISABLED:FILE_TRANSFER] While the file bridge is off, the webhook only serves
        # bot commands: the relay serializer/identity lookup is skipped so that real
        # platform updates (/start, /ask, ...) are accepted.
        # Re-enable: FEATURE_FILE_TRANSFER=true
        if not FEATURE_FLAGS["FILE_TRANSFER"]:
            data = request.data if isinstance(request.data, dict) else {}
            self._record_sender(data)
            extracted = self._extract_update_text(data)
            chat_id, user_id, text = extracted or ("", "", "")

            # Payment updates must be answered first (Bale allows only 10s).
            if FEATURE_FLAGS["PAYMENTS"]:
                if self._handle_pre_checkout(data):
                    return Response({"ok": True, "event": "pre_checkout"}, status=200)
                if self._handle_successful_payment(data, chat_id, user_id):
                    return Response({"ok": True, "event": "successful_payment"}, status=200)
            # Inline-button presses (admin approvals, navigation, actions) work
            # whether or not payments are enabled.
            if self._handle_callback_query(data):
                return Response({"ok": True, "event": "callback"}, status=200)

            # An upload is handled before its own caption: a photo/document
            # that carries a tool label ("/extract", "📄 استخراج متن") must run
            # the tool on this very file, not fall through to the text path.
            # ``_handle_document`` returns False for captions it does not own,
            # so a non-tool command ("/ask …") is still dispatched as text.
            if self._handle_document(data, *self._extract_sender(data)):
                return Response({"ok": True, "event": "document"}, status=200)

            handled = bool(extracted) and self._handle_webhook_text(
                request,
                chat_id,
                user_id,
                text,
                sender=self._sender_of(data),
            )
            return Response(
                {"ok": True, "command_handled": bool(handled)},
                status=status.HTTP_200_OK,
            )

        serializer = PlatformWebhookRelaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        # Find linked user for this external identity
        identity = (
            ExternalIdentity.objects.filter(
                platform=self.source_platform,
                external_user_id=validated["source_user_id"],
            )
            .select_related("user")
            .first()
        )

        if not identity:
            return Response(
                {"detail": "No linked user found for source identity."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Check for duplicate transfer
        idempotency_key = validated.get("idempotency_key")
        existing = check_duplicate_transfer(identity.user, idempotency_key)
        if existing:
            return Response(
                format_transfer_response(existing, duplicate=True), status=status.HTTP_200_OK
            )

        # Create new transfer
        transfer = BridgeTransfer.objects.create(
            user=identity.user,
            source_platform=self.source_platform,
            target_platform=validated["target_platform"],
            source_file_ref=validated["source_file_ref"],
            target_chat_ref=validated["target_chat_ref"],
            caption=validated.get("caption", ""),
            idempotency_key=idempotency_key,
            trigger_source=f"webhook:{self.source_platform}",
        )
        process_bridge_transfer.delay(transfer.id)

        return Response(
            format_transfer_response(transfer, queued=True), status=status.HTTP_202_ACCEPTED
        )


class TelegramHealthCheckAPIView(APIView):
    """Readiness probe for the Telegram deployment."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Report whether the bot is configured well enough to answer on Telegram."""
        import os

        token = bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
        from apps.core.permissions import main_admin_id, platform_enabled, platform_switch_report

        return Response(
            {
                "status": "ok",
                "service": "nodia-bot",
                "platform": "telegram",
                "enabled": platform_enabled("telegram"),
                "platforms": platform_switch_report(),
                "bot_token_configured": token,
                "admin_user_id": main_admin_id("telegram"),
            },
            status=status.HTTP_200_OK,
        )


class TelegramWebhookAPIView(BasePlatformWebhookAPIView):
    """Telegram webhook handler.

    Telegram sends its shared secret in ``X-Telegram-Bot-Api-Secret-Token``
    rather than Bale's ``X-Webhook-Secret``.
    """

    source_platform = "telegram"
    secret_env_name = "TELEGRAM_WEBHOOK_SECRET"
    secret_header = "HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN"

    def post(self, request, *args, **kwargs):
        """Honour ``TELEGRAM_ENABLED`` before doing anything else."""
        from apps.core.permissions import platform_enabled

        if not platform_enabled("telegram"):
            return Response(
                {"ok": True, "note": "Telegram disabled — set TELEGRAM_ENABLED=true"},
                status=200,
            )
        return self._post(request, *args, **kwargs)


class BaleWebhookAPIView(BasePlatformWebhookAPIView):
    """Bale webhook handler.

    Bale is **temporarily disabled** (``BALE_ENABLED=false``): the endpoint stays
    registered and the handler below is untouched, it just answers with a short
    notice instead of processing updates. Set ``BALE_ENABLED=true`` to bring the
    platform back — no code change required.
    """

    source_platform = "bale"
    secret_env_name = "BALE_WEBHOOK_SECRET"

    def post(self, request, *args, **kwargs):
        """Refuse politely while Bale is disabled, otherwise handle normally."""
        from apps.core.permissions import platform_enabled

        if not platform_enabled("bale"):
            return Response({"ok": True, "note": "Bale disabled — use Telegram"}, status=200)
        return self._post(request, *args, **kwargs)


class MiniAppView(APIView):
    """Serves the Telegram Mini App page (plans)."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Render the Mini App.

        ``?initData=`` is validated when present so the page only trusts
        Telegram-signed user data.
        """
        import os

        from apps.bridge.miniapp import MiniAppError, mini_app_html, verify_init_data
        from apps.subscriptions.services import SubscriptionService

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        init_data = request.GET.get("initData", "")
        user_id = ""
        if init_data:
            try:
                user = verify_init_data(init_data, token)
                user_id = str(user.get("id", ""))
            except MiniAppError:
                # Never trust an unsigned payload; the page still renders.
                user_id = ""

        plans = [
            {"title": p.title, "price": p.price, "code": p.code}
            for p in SubscriptionService.active_plans()
        ]
        html = mini_app_html(plans)
        return Response(
            html,
            status=200,
            content_type="text/html; charset=utf-8",
            headers={"X-Telegram-User-Id": user_id} if user_id else None,
        )


class RubikaWebhookAPIView(BasePlatformWebhookAPIView):
    source_platform = "rubika"
    secret_env_name = "RUBIKA_WEBHOOK_SECRET"

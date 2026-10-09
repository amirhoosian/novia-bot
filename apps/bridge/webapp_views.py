"""The Telegram Mini App page and its JSON API.

The page is served from this host (no purchased domain needed — a
``*.nip.io`` hostname with a real certificate is enough). The browser never
gets to assert who the user is: it POSTs Telegram's signed ``initData`` to
:func:`WebAppVerifyView`, which re-computes the HMAC with the bot token and
only then returns any account data. Every other endpoint repeats that check
before serving anything.

Views here stay thin — auth, then a call into
:mod:`apps.bridge.webapp_services` or :mod:`apps.core.roles`, then a response.
"""

from __future__ import annotations

import logging
import os

from django.core.files.uploadedfile import UploadedFile
from django.http import HttpResponse
from django.shortcuts import render
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.bridge import webapp_services as svc
from apps.bridge.miniapp import MiniAppError, verify_init_data
from apps.core.permissions import is_main_admin
from apps.core.roles import ROLE_BADGES, RoleError, RoleFacts, RoleService
from apps.files.services import FileResult, FileToolError

logger = logging.getLogger(__name__)

VERIFY_PATH = "/api/v1/webapp/verify/"

#: Where a gateway sends the browser back after the payment attempt.
TOPUP_CALLBACK_PATH = "/api/v1/payments/topup/callback/"

#: The screen the callback lands on after verification.
TOPUP_RESULT_PATH = "/webapp/#/topup"

#: The Mini App is a Telegram surface, so its users are Telegram users.
PLATFORM = "telegram"

#: What the browser shows once a processed file landed in the user's Telegram PM.
PV_DELIVERY_TEXT = "فایل پردازش‌شده به پی‌وی تلگرام شما ارسال شد 📥"


def _user_facts(user_id: str, platform: str = "telegram") -> dict:
    """Collect what we know about a user, for the Mini App panel.

    Args:
        user_id: Platform user id taken from the verified ``initData``.
        platform: Platform name.

    Returns:
        A dict with subscription, wallet and usage figures.
    """
    from apps.chat.models import ChatMessage
    from apps.files.models import UploadedFile
    from apps.payments.models import PaymentRequest, PaymentRequestStatus
    from apps.subscriptions.services import SubscriptionService
    from apps.users.models import UserProfile
    from apps.wallet.services import WalletService

    profile = UserProfile.objects.filter(platform=platform, user_id=str(user_id)).first()
    subscription = SubscriptionService.get(user_id=user_id, platform=platform)
    requests = PaymentRequest.objects.filter(user_id=str(user_id), platform=platform)

    return {
        "user_id": str(user_id),
        "name": profile.display_name if profile else "",
        "username": profile.username if profile else "",
        "first_seen_at": profile.first_seen_at.isoformat() if profile else "",
        "subscription": subscription.plan.title if subscription and subscription.plan else "",
        "subscription_active": bool(subscription and subscription.is_valid),
        "expires_at": (
            subscription.expires_at.isoformat() if subscription and subscription.expires_at else ""
        ),
        "balance": WalletService.balance_of(user_id=user_id, platform=platform),
        "message_count": ChatMessage.objects.filter(
            platform=platform, platform_user_id=str(user_id)
        ).count(),
        "file_count": UploadedFile.objects.filter(platform=platform, user_id=str(user_id)).count(),
        "purchase_count": requests.filter(status=PaymentRequestStatus.APPROVED).count(),
        "total_paid": sum(r.amount for r in requests.filter(status=PaymentRequestStatus.APPROVED)),
        "is_admin": is_main_admin(str(user_id), platform) or _is_sub_admin(str(user_id), platform),
        "role": _identity_role(user_id, platform),
        "permissions": _identity_permissions(user_id, platform),
    }


def _identity_role(user_id: str, platform: str) -> str:
    """The effective role from the single authoritative resolver."""
    from apps.adminpanel.auth import AdminAuth

    return AdminAuth.resolve(user_id=str(user_id), platform=platform).role


def _identity_permissions(user_id: str, platform: str) -> list[str]:
    """The granted permissions from the single authoritative resolver."""
    from apps.adminpanel.auth import ADMIN_PERMISSIONS, AdminAuth

    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    if identity.is_owner:
        return list(ADMIN_PERMISSIONS)
    return sorted(identity.permissions)


def _is_sub_admin(user_id: str, platform: str) -> bool:
    """Return whether the user is a sub-admin (not the main admin)."""
    from apps.adminpanel.services import AdminService

    return AdminService.is_admin(user_id, platform=platform)


def _authenticate(request) -> str:
    """Verify the ``initData`` on a request and return the caller's id.

    Args:
        request: Incoming DRF request carrying ``init_data`` in the body, the
            ``X-Init-Data`` header, or the query string.

    Returns:
        The verified platform user id.

    Raises:
        MiniAppError: When the signature is missing or invalid.
    """
    init_data = ""
    body = getattr(request, "data", None) or {}
    if isinstance(body, dict):
        init_data = body.get("init_data") or body.get("initData") or ""
    if not init_data:
        init_data = request.headers.get("X-Init-Data", "")
    if not init_data:
        init_data = request.query_params.get("init_data", "")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    user = verify_init_data(init_data, token)
    return str(user.get("id", ""))


class WebAppVerifyView(APIView):
    """Validate Telegram's ``initData`` and return the account facts."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        """Verify the signature and return the user's data.

        Returns:
            ``200`` with the account facts, or ``403`` when the signature is
            missing or does not match.
        """
        init_data = (request.data or {}).get("init_data") or request.query_params.get(
            "init_data", ""
        )
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        try:
            user = verify_init_data(init_data, token)
        except MiniAppError as exc:
            # Keep the rejected payload: when the HMAC does not match, the
            # exact string is the only way to tell which convention Telegram
            # signed (and the app logs are private to this host anyway).
            logger.warning("Rejected initData (%s): %s", exc, init_data)
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        user_id = str(user.get("id", ""))
        facts = _user_facts(user_id)
        facts["role"] = RoleService.facts(user_id=user_id, platform="telegram").as_dict()
        return Response({"ok": True, "user": facts})


class WebAppStateView(APIView):
    """Bootstrap payload: dashboard + wallet + tool catalog in one call.

    Accepts both GET (with ``init_data`` query param) and POST (with
    ``init_data`` in JSON body) so the Mini App can use whichever transport
    works through the reverse proxy.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        return self._handle(request)

    def post(self, request, *args, **kwargs):
        return self._handle(request)

    def _handle(self, request):
        try:
            user_id = _authenticate(request)
        except MiniAppError as exc:
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response({"ok": True, **svc.state(user_id=user_id, platform=PLATFORM)})


class WebAppConvertView(APIView):
    """Run one offline tool on an uploaded file (or pasted text).

    This is the WebApp's twin of the bot's file pipeline: same
    :func:`run_file_action`, same magic-byte detection, but the per-role size
    gate from :class:`RoleService` is enforced *before* any bytes are decoded.
    """

    permission_classes = [permissions.AllowAny]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, *args, **kwargs):
        """Convert a file and hand the result back.

        Returns:
            ``200`` with the transformed text, or — for a binary result with
            ``FILE_PV_DELIVERY`` on — a JSON confirmation after the file was
            pushed to the user's Telegram PM; the legacy ``200`` attachment
            when the flag is off, ``403`` for an over-limit file, ``400`` for
            a bad tool request and ``502`` when the PM delivery failed.
        """
        try:
            user_id = _authenticate(request)
        except MiniAppError as exc:
            return _rejected(str(exc))

        upload = request.data.get("file")
        if not isinstance(upload, UploadedFile):
            return Response(
                {"ok": False, "error": "فایلی ارسال نشده است."}, status=status.HTTP_400_BAD_REQUEST
            )

        # The per-role size gate runs on the raw upload length — before decode
        # or processing — so an oversized free-tier file is rejected at once.
        try:
            facts = RoleService.check_size(user_id=user_id, platform=PLATFORM, size=upload.size)
        except RoleError as exc:
            role = RoleService.facts(user_id=user_id, platform=PLATFORM).as_dict()
            return Response(
                {"ok": False, "error": str(exc), "role": role},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Plan quota: one slot per attempt, counted only once the size gate
        # passed so a rejected upload never burns the user's daily budget.
        from apps.billing.services import QuotaError, QuotaService

        try:
            QuotaService.consume(
                user_id=user_id,
                platform=PLATFORM,
                scope="tool",
                action=str(request.data.get("action", ""))[:50],
                detail={
                    "file_name": str(getattr(upload, "name", ""))[:100],
                    "size_bytes": int(getattr(upload, "size", 0) or 0),
                },
            )
        except QuotaError as exc:
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        data = upload.read()
        try:
            result = _run_action(
                action=str(request.data.get("action", "")),
                data=data,
                filename=upload.name or "file",
                argument=str(request.data.get("argument", "") or ""),
            )
        except FileToolError as exc:
            logger.info("WebApp convert rejected: %s", exc)
            return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:  # pragma: no cover - defensive: never leak a traceback
            logger.warning("WebApp convert failed", exc_info=True)
            return Response(
                {"ok": False, "error": "پردازش فایل ممکن نشد."}, status=status.HTTP_400_BAD_REQUEST
            )

        return _tool_response(result, facts, user_id=user_id)


def _rejected(error: str) -> Response:
    """Return the 403 body every unauthenticated endpoint shares."""
    return Response({"ok": False, "error": error}, status=status.HTTP_403_FORBIDDEN)


# --- wallet top-up (Task 2) ------------------------------------------------


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_topup(request):
    """Start a wallet top-up from the Mini App.

    The browser posts ``{"init_data": …, "amount": <rials>, "method": …}``.
    With a configured gateway the response carries ``payment_url`` and the
    browser is sent straight to the bank page; without one the response
    carries the card number and the row waits for a receipt.

    Returns:
        ``200`` with the top-up and the screen config, ``403`` for a bad
        signature, ``400`` when the request cannot be served (paused sales,
        bad amount, missing card/gateway), ``502`` when the gateway itself
        refused the payment request.
    """
    from apps.payments import gateways as gw
    from apps.payments.topup import TopUpError, TopUpService
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["WALLET"]:
        return _rejected("کیف پول غیرفعال است.")
    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))

    body = request.data or {}
    try:
        topup = TopUpService.create(
            user_id=user_id,
            platform=PLATFORM,
            amount=body.get("amount", 0),
            method=str(body.get("method", "auto") or "auto"),
            callback_url=request.build_absolute_uri(TOPUP_CALLBACK_PATH),
            username=str(body.get("username", "") or ""),
        )
    except TopUpError as exc:
        logger.info("WebApp top-up refused for %s: %s", user_id, exc)
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except gw.GatewayError as exc:
        logger.warning("WebApp top-up gateway failure for %s: %s", user_id, exc)
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_402_PAYMENT_REQUIRED)
    except Exception:  # pragma: no cover - defensive: never leak a traceback
        logger.exception("WebApp top-up failed for %s", user_id)
        return Response(
            {"ok": False, "error": "درخواست شارژ ثبت نشد. دوباره تلاش کنید."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response(
        {
            "ok": True,
            "topup": TopUpService.as_dict(topup),
            "config": TopUpService.config(),
        }
    )


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_topup_list(request):
    """Return the top-up screen config and the caller's recent top-ups.

    Returns:
        ``200`` with ``config`` + ``topups``, ``403`` for a bad signature.
    """
    from apps.payments.topup import TopUpService

    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))
    return Response(
        {
            "ok": True,
            "config": TopUpService.config(),
            "topups": [TopUpService.as_dict(row) for row in TopUpService.recent(user_id, PLATFORM)],
        }
    )


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_topup_receipt(request):
    """Attach a card-to-card receipt to a pending top-up.

    The upload must belong to the caller; approval stays with the owner —
    this endpoint never credits the wallet by itself.

    Returns:
        ``200`` with the updated top-up, ``403`` for a bad signature,
        ``400`` when the receipt is rejected (foreign row, oversized, already
        decided).
    """
    from apps.payments.topup import MAX_RECEIPT_BYTES, TopUpError, TopUpService

    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))

    upload = request.data.get("receipt")
    if not isinstance(upload, UploadedFile):
        return Response(
            {"ok": False, "error": "تصویر رسید ارسال نشده است."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if upload.size and upload.size > MAX_RECEIPT_BYTES:
        return Response(
            {"ok": False, "error": "حجم تصویر رسید بیش از حد مجاز است."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        topup = TopUpService.attach_receipt(
            topup_id=int(request.data.get("topup_id", 0) or 0),
            user_id=user_id,
            filename=upload.name or "receipt.jpg",
            data=upload.read(),
        )
    except TopUpError as exc:
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except (TypeError, ValueError):
        return Response(
            {"ok": False, "error": "شناسه درخواست نامعتبر است."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response({"ok": True, "topup": TopUpService.as_dict(topup)})


def _tool_response(result: FileResult, facts: RoleFacts, *, user_id: str) -> HttpResponse:
    """Serialise a :class:`FileResult` for the Mini App.

    Text results come back as JSON for the inline viewer. Binary results are
    pushed straight into the user's Telegram private message through the
    platform connector (``FILE_PV_DELIVERY``): the browser only renders the
    Persian confirmation — it never receives a raw download link. With the
    flag off the legacy behaviour streams the bytes as an HTTP attachment.

    Args:
        result: Outcome of the offline tool.
        facts: Role facts of the caller (echoed in the JSON payload).
        user_id: Telegram user id — the private chat that receives the file.

    Returns:
        JSON ``Response`` for text results and delivered files; an
        ``HttpResponse`` attachment when the flag is off; a ``502`` JSON
        answer with a Persian retry message when the Telegram send fails.
    """
    from config.feature_flags import FEATURE_FLAGS

    # A text result stays inline for the browser even when it also ships a
    # .txt payload (extraction and OCR always do now): the Mini App renders the
    # text and the document is pushed to the private message below, so Persian
    # content is never truncated by a chat-size limit in the browser either.
    if result.data and (result.mime_type or "") == "text/plain":
        if FEATURE_FLAGS["FILE_PV_DELIVERY"]:
            _push_to_pv(result, user_id=user_id)
        return Response(
            {
                "ok": True,
                "text": result.text,
                "summary": result.summary,
                "stats": result.stats,
                "role": facts.as_dict(),
            }
        )

    if result.data:
        if FEATURE_FLAGS["FILE_PV_DELIVERY"]:
            return _deliver_to_pv(result, facts, user_id=user_id)
        # [DISABLED:FILE_PV_DELIVERY] legacy browser download — used only
        # while FEATURE_FILE_PV_DELIVERY=false (never delete this branch).
        response = HttpResponse(
            result.data, content_type=result.mime_type or "application/octet-stream"
        )
        response["Content-Disposition"] = f'attachment; filename="{result.filename or "result"}"'
        # Headers are latin-1 on the wire: keep the Persian summary readable.
        response["X-Result-Summary"] = _latin1(result.summary)
        return response
    return Response(
        {
            "ok": True,
            "text": result.text,
            "summary": result.summary,
            "stats": result.stats,
            "role": facts.as_dict(),
        }
    )


def _push_to_pv(result: FileResult, *, user_id: str) -> bool:
    """Best-effort push of a ``.txt`` result to the user's private message.

    Args:
        result: The tool outcome carrying a ``.txt`` payload.
        user_id: Telegram user id.

    Returns:
        ``True`` when the document was delivered.
    """
    from apps.platforms.base import PlatformFile
    from apps.platforms.registry import get_connector

    try:
        get_connector("telegram").upload_file(
            file=PlatformFile(
                content=result.data or b"",
                filename=result.filename or "result.txt",
                mime_type=result.mime_type or "text/plain",
            ),
            target_chat_ref=str(user_id),
            caption=(result.summary or "")[:1024],
        )
        return True
    except Exception:
        # The browser still has the text inline, so a failed push is cosmetic.
        logger.info("Could not push the .txt result to the private message", exc_info=True)
        return False


def _deliver_to_pv(result: FileResult, facts: RoleFacts, *, user_id: str) -> HttpResponse:
    """Send a binary result to the user's Telegram private message.

    Uses the platform connector's ``sendDocument`` port so the same bytes the
    bot path would upload land in the PM, with the tool summary as caption.

    Args:
        result: Binary outcome of the offline tool.
        facts: Role facts of the caller (echoed in the JSON payload).
        user_id: Telegram user id — the private chat that receives the file.

    Returns:
        JSON ``200`` ``{"delivered": true, "text": PV_DELIVERY_TEXT, …}`` on
        success, or JSON ``502`` with a Persian retry message when the
        connector refuses (bot blocked, network, oversized file).
    """
    from apps.platforms.base import PlatformFile
    from apps.platforms.registry import get_connector

    try:
        get_connector(PLATFORM).upload_file(
            PlatformFile(
                content=result.data or b"",
                filename=result.filename or "result",
                mime_type=result.mime_type or "application/octet-stream",
            ),
            target_chat_ref=str(user_id),
            caption=(result.summary or "")[:1024],
        )
    except Exception:  # noqa: BLE001 - a failed PM send must degrade to a message
        logger.warning("PV delivery failed for user %s", user_id, exc_info=True)
        return Response(
            {"ok": False, "error": "ارسال فایل به پی‌وی تلگرام ممکن نشد؛ لطفاً دوباره تلاش کنید."},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    return Response(
        {
            "ok": True,
            "delivered": True,
            "text": PV_DELIVERY_TEXT,
            "summary": result.summary,
            "stats": result.stats,
            "role": facts.as_dict(),
        }
    )


def _latin1(value: str) -> str:
    """Make a Persian string safe to put in an HTTP header."""
    return value.encode("utf-8", "ignore").decode("latin-1", "ignore")


def _run_action(*, action: str, data: bytes, filename: str, argument: str) -> FileResult:
    """Dispatch to the offline tool layer with the given bytes.

    Text-only tools accept pasted text as well as a text file; the rest are
    handed straight to :func:`run_file_action`, which detects the real format
    from the magic bytes.

    Args:
        action: Tool id.
        data: Raw file bytes.
        filename: Original name.
        argument: Optional argument.

    Returns:
        A :class:`~apps.files.services.FileResult`.

    Raises:
        FileToolError: For an unknown action or a failed tool.
    """
    from apps.files.services import extract_text
    from apps.files.tools import run_file_action, run_text_action

    if svc.is_text_only(action):
        text = data.decode("utf-8") if _looks_like_text(data) else extract_text(data, filename)
        return run_text_action(action, text, argument)
    return run_file_action(action, data, filename, argument)


def _looks_like_text(data: bytes) -> bool:
    """Whether a payload should be treated as pasted text rather than a file."""
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_wallet(request):
    """Wallet balance, plans and transaction history for the signed-in user."""
    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))
    return Response({"ok": True, **svc.wallet(user_id=user_id, platform=PLATFORM)})


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
def webapp_admin_overview(request):
    """Admin KPI dashboard (owner/admin only)."""
    try:
        user_id = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))
    try:
        overview = svc.admin_overview(user_id=user_id, platform=PLATFORM)
    except PermissionError as exc:
        return _rejected(str(exc))
    return Response({"ok": True, **overview})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_set_role(request):
    """Change a user's role (owner/admin only)."""
    try:
        caller = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))
    if not RoleService.is_staff(user_id=caller, platform=PLATFORM):
        return _rejected("دسترسی مدیریتی لازم است.")

    body = request.data or {}
    target = str(body.get("user_id", "")).strip()
    role = str(body.get("role", "")).strip()
    if not target or not role:
        return Response(
            {"ok": False, "error": "user_id و role الزامی است."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    # Hard boundary: an admin may never mint another admin (or an owner) —
    # otherwise the first sub-admin who reaches this endpoint could promote
    # themselves. See apps.adminpanel.rbac.
    from apps.adminpanel import rbac

    if not rbac.may_grant_role(caller, role, platform=PLATFORM):
        return _rejected(rbac.deny_message("grant_role"))
    try:
        facts = RoleService.set_role(user_id=target, platform=PLATFORM, role=role)
    except RoleError as exc:
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"ok": True, "role": facts.as_dict()})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def webapp_ask(request):
    """Ask the AI assistant from the Mini App.

    The browser sends ``{"init_data": …, "question": …}``; the answer comes
    from the same :func:`apps.ai_services.answer` the bot's ``/ask`` uses, so
    both surfaces always agree.

    Returns:
        ``200`` with the answer, ``403`` for a bad signature or when the AI
        feature is off, ``400`` for an empty question.
    """
    from config.feature_flags import FEATURE_FLAGS

    if not FEATURE_FLAGS["AI_ASK"]:
        return _rejected("دستیار هوش مصنوعی غیرفعال است.")
    try:
        caller = _authenticate(request)
    except MiniAppError as exc:
        return _rejected(str(exc))

    from apps.ai_services import AICommandError, answer

    question = str((request.data or {}).get("question", "")).strip()
    if not question:
        return Response(
            {"ok": False, "error": "سؤالتان را بنویسید."}, status=status.HTTP_400_BAD_REQUEST
        )
    try:
        text = answer(question, user_id=caller, platform=PLATFORM, feature="webapp_ask")
    except AICommandError as exc:
        return Response({"ok": False, "error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:  # pragma: no cover - provider/network failures
        logger.warning("WebApp AI ask failed", exc_info=True)
        return Response(
            {"ok": False, "error": "پاسخی دریافت نشد. دوباره تلاش کنید."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response({"ok": True, "answer": text})


class WebAppPageView(APIView):
    """Serve the Mini App single-page UI."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        """Render the full dark-themed WebApp shell.

        The page is real HTML (not JSON) so the browser renders it directly and
        the JS inside can boot against the API. It carries no user data — the
        SPA fetches that from ``/api/v1/webapp/state/`` after verifying
        ``initData``.

        Returns:
            The HTML document as a ``text/html`` response.
        """
        return HttpResponse(
            render(
                request,
                "bridge/webapp.html",
                {"role_badges": ROLE_BADGES},
            ).content,
            content_type="text/html; charset=utf-8",
        )

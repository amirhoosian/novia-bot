"""``/api/v1/admin/ai/keys/`` — owner-only CRUD for the AI gateway keys.

Same contract as the billing admin API: :func:`superadmin_required`
(stamped initData + owner check + rate limit) in front of every route, a
**mandatory reason** on every mutation, and an ``aikey_cfg`` audit row.
Views only parse and orchestrate — validation and storage live in
:mod:`apps.ai.services`. Responses carry the *masked* key only: the raw
secret never leaves the database.
"""

from __future__ import annotations

from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from apps.adminpanel.webapi import superadmin_required
from apps.ai.services import AIKeyError, create_key, key_row, key_rows, mutate_key

#: The admin API speaks for Telegram users (same as the billing panel).
PLATFORM = "telegram"


def _bad(error: str) -> Response:
    """Return the shared ``400`` body."""
    return Response({"ok": False, "error": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _ok(**payload) -> Response:
    """Return the shared ``200`` body."""
    return Response({"ok": True, **payload})


def _reason(body) -> str:
    """Extract the mandatory audit reason from a payload."""
    return str((body or {}).get("reason", ""))


@api_view(["GET", "POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_ai_keys(request, caller):
    """List every key masked (GET) or create one (POST, reason needed)."""
    from apps.adminpanel.restrictions import audit

    if request.method == "GET":
        return _ok(keys=key_rows())

    body = request.data or {}
    reason = _reason(body)
    if not str(reason).strip():
        return _bad("دلیل عملیات الزامی است.")
    try:
        key = create_key(
            label=str(body.get("label", "")),
            api_key=str(body.get("api_key", "")),
            provider=str(body.get("provider", "")),
            api_base=str(body.get("api_base", "")),
            model=str(body.get("model", "")),
        )
    except AIKeyError as exc:
        return _bad(str(exc))
    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="aikey_cfg",
        target_id=str(key.pk),
        reason=reason[:255],
        detail={
            "op": "create",
            "label": key.label,
            "provider": key.provider,
            "masked": key.masked,
        },
    )
    return _ok(key=key_row(key), keys=key_rows())


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@superadmin_required
def admin_ai_key_update(request, caller):
    """Toggle ``active`` or delete one key (reason needed)."""
    from apps.adminpanel.restrictions import audit

    body = request.data or {}
    reason = _reason(body)
    if not str(reason).strip():
        return _bad("دلیل عملیات الزامی است.")
    try:
        key_id = int(body.get("id", 0))
    except (TypeError, ValueError):
        return _bad("شناسه کلید نامعتبر است.")
    action = str(body.get("action", "")).strip()
    if action not in {"toggle", "delete"}:
        return _bad("عملیات نامعتبر است (toggle یا delete).")
    try:
        key = mutate_key(key_id, action)
    except AIKeyError as exc:
        return _bad(str(exc))
    audit(
        notify=True,
        admin_id=caller,
        platform=PLATFORM,
        action="aikey_cfg",
        target_id=str(key_id),
        reason=reason[:255],
        detail={
            "op": action,
            "label": key.label,
            "active": bool(key.active),
            "masked": key.masked,
        },
    )
    return _ok(key=key_row(key), keys=key_rows())

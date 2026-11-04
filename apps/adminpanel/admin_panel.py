"""The Admin panel available to every authorized Admin (not just the Owner).

This is the operational half of the admin system: user search, user
management, admin management, wallet adjustments, bans, special status,
statistics and broadcast. It is driven entirely by shared services in
:mod:`apps.adminpanel.auth` and :mod:`apps.adminpanel.domain`, so the same
operation performed from the WebApp executes identical logic and writes
identical audit rows.

Navigation edits the message in place and every screen ends with a back
row. The admin-management section (``admins.manage``) only ever renders for
the owner; a sub-admin is refused by the router even with a crafted press.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from django.core.cache.backends.filebased import FileBasedCache
from django.db.models import Q
from django.utils import timezone

from apps.bridge.callbacks import register_callback
from apps.bridge.menu import is_reply_key_label

from .auth import AdminAuth, AuthorizationError, Identity
from .domain import AdminError, AdminService

logger = logging.getLogger(__name__)

PANEL_PREFIX = "apan:"

#: Prompt token armed while the user section expects a search query.
SEARCH_PROMPT = "search"

#: Screens per row: (label, token).
MENU_ITEMS: tuple[tuple[str, str], ...] = (
    ("📊 آمار", "stats"),
    ("👥 کاربران", "users"),
    ("🛡 مدیریت ادمین‌ها", "admins"),
    ("💰 مالی", "money"),
    ("📢 پیام همگانی", "broadcast"),
)

_BACK_LABEL = "◀️ بازگشت"
_CLOSE_LABEL = "❌ بستن"
_HOME = f"{PANEL_PREFIX}home"
_BACK = f"{PANEL_PREFIX}home"

#: How many users one search page shows.
USERS_PER_PAGE = 8

#: Pagination cursors: ``platform:user`` → the query it is paging through.
_SEARCH: dict[str, str] = {}

# --- Prompt store (file-backed, shared across workers) -----------------------

_PROMPT_CACHE_DIR = Path(os.getenv("PROMPT_CACHE_DIR", "/tmp/novia_admin_prompts"))
_PROMPT_CACHE = FileBasedCache(str(_PROMPT_CACHE_DIR), {"timeout": 3600})  # 1 hour TTL

# File-based lock for atomic take operations (works across workers on POSIX).
# Note: This provides best-effort atomicity on local filesystems. On NFS or
# other network filesystems, flock may not be reliable. For production
# deployments requiring strict atomicity across workers, consider using a
# Redis or database-backed store instead.
_PROMPT_LOCK_DIR = _PROMPT_CACHE_DIR / ".locks"

def _prompt_key(platform: str, user_id: str) -> str:
    """Build cache key for a prompt."""
    return f"admin_prompt:{platform}:{user_id}"

def _lock_path(key: str) -> Path:
    """Return the lock file path for a cache key."""
    # Use a hash of the key to avoid filesystem issues with long/special chars
    import hashlib
    h = hashlib.sha256(key.encode()).hexdigest()[:16]
    return _PROMPT_LOCK_DIR / f"{h}.lock"

def _ensure_dirs() -> None:
    """Ensure cache and lock directories exist with secure permissions."""
    _PROMPT_CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    _PROMPT_LOCK_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)

# Initialize directories on module load
_ensure_dirs()


def _acquire_lock(key: str, timeout: float = 5.0) -> tuple[object | None, bool]:
    """Acquire a file-based lock for the given cache key.

    Returns:
        Tuple of (lock_file_handle, acquired). If not acquired, handle is None.
    """
    import fcntl
    import time

    lock_path = _lock_path(key)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Open in append mode to create if not exists, then truncate
    fh = open(lock_path, "w")
    start = time.monotonic()
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh, True
        except BlockingIOError:
            if time.monotonic() - start >= timeout:
                fh.close()
                logger.warning(
                    "Prompt lock timeout for key %s after %.1fs",
                    key, timeout
                )
                return None, False
            time.sleep(0.01)
        except OSError as e:
            logger.warning("Prompt lock error for key %s: %s", key, e)
            fh.close()
            return None, False


def _release_lock(fh: object) -> None:
    """Release a previously acquired lock."""
    if fh is not None:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


def _prompt_key(platform: str, user_id: str) -> str:
    """Build cache key for a prompt."""
    return f"admin_prompt:{platform}:{user_id}"


def _arm_prompt(platform: str, user_id: str, token: str) -> None:
    """Remember that the next message from this Admin is a target."""
    _ensure_dirs()
    key = _prompt_key(platform, user_id)
    try:
        _PROMPT_CACHE.set(key, token, timeout=3600)
        logger.debug("Prompt armed for %s:%s (token=%s)", platform, user_id, token[:20] if token else "empty")
    except OSError as e:
        logger.exception("Failed to arm prompt for %s:%s: %s", platform, user_id, e)
        raise


def _take_prompt(platform: str, user_id: str) -> str | None:
    """Return and forget the armed prompt token atomically.

    Uses a file-based lock to prevent concurrent consumers from reading
    the same prompt. On lock failure or cache error, returns None and logs.
    """
    _ensure_dirs()
    key = _prompt_key(platform, user_id)
    fh, acquired = _acquire_lock(key)
    if not acquired:
        logger.warning("Failed to acquire lock for take_prompt(%s)", key)
        return None
    try:
        token = _PROMPT_CACHE.get(key)
        if token is not None:
            try:
                _PROMPT_CACHE.delete(key)
                logger.debug("Prompt consumed for %s (token=%s)", key, token[:20] if token else "empty")
            except OSError as e:
                logger.exception("Failed to delete prompt after consume: %s", e)
                # Do not return token if delete failed — treat as failure
                return None
        return token
    except OSError as e:
        logger.exception("Cache error during take_prompt for %s: %s", key, e)
        return None
    finally:
        _release_lock(fh)


def has_prompt(platform: str, user_id: str) -> bool:
    """Whether this Admin has an armed text prompt.

    Returns False on cache errors (treats unavailable cache as no prompt).
    """
    try:
        return _PROMPT_CACHE.has_key(_prompt_key(platform, user_id))
    except OSError as e:
        logger.warning("Prompt cache read failed for %s:%s: %s", platform, user_id, e)
        return False


def clear_all() -> None:
    """Forget every armed prompt (used by tests)."""
    import shutil
    try:
        if _PROMPT_CACHE_DIR.exists():
            shutil.rmtree(_PROMPT_CACHE_DIR, ignore_errors=True)
    except OSError as e:
        logger.warning("Failed to clear prompt cache directory: %s", e)
    global _PROMPT_CACHE
    _PROMPT_CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    global _PROMPT_CACHE
    _PROMPT_CACHE = FileBasedCache(str(_PROMPT_CACHE_DIR), {"timeout": 3600})


# Test helper to inspect prompt state
def _get_prompt_token(platform: str, user_id: str) -> str | None:
    """Get the current prompt token for testing (does not consume it)."""
    try:
        return _PROMPT_CACHE.get(_prompt_key(platform, user_id))
    except OSError as e:
        logger.warning("Prompt cache peek failed for %s:%s: %s", platform, user_id, e)
        return None


# --- rendering --------------------------------------------------------------


def _rows(*items: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """Build button rows and always append the back row."""
    out = [list(row) for row in items if row]
    out.append([(_BACK_LABEL, _BACK)])
    return out


def _home_screen(identity: Identity) -> dict:
    """The admin home screen: the sections this Admin may open."""
    rows = [
        [(label, f"{PANEL_PREFIX}{token}")]
        for label, token in MENU_ITEMS
        if _allowed(identity, token)
    ]
    rows.append([(_CLOSE_LABEL, f"{PANEL_PREFIX}close")])
    return {
        "text": (
            "⚙️ <b>پنل مدیریت</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"نقش شما: <b>{_role_label(identity)}</b>\n\n"
            "یکی از بخش‌ها را انتخاب کنید:"
        ),
        "markup": _markup(rows),
    }


#: Section token → the permission that opens it. ``admins.manage`` is an
#: owner-only key, so the admin-management section never renders for a
#: sub-admin (strict visibility, and the router re-checks it too).
SECTION_PERMISSIONS: dict[str, str] = {
    "stats": "statistics.view",
    "users": "users.view",
    "admins": "admins.manage",
    "money": "wallet.view",
    "broadcast": "broadcast.send",
}


def _allowed(identity: Identity, token: str) -> bool:
    """Whether this Admin may open ``token``."""
    permission = SECTION_PERMISSIONS.get(token, "")
    return bool(permission) and identity.can(permission)


def _role_label(identity: Identity) -> str:
    """Persian label of the identity's role."""
    return {
        "owner": "مدیر اصلی",
        "admin": "ادمین",
        "premium": "کاربر ویژه",
        "free": "کاربر",
    }.get(identity.role, identity.role)


def _markup(rows: list[list[tuple[str, str]]]) -> dict:
    """Serialize button rows into a platform inline markup."""
    from apps.platforms.bale import build_inline_markup

    return build_inline_markup(rows)


def _stats_screen(identity: Identity) -> dict:
    """The statistics section."""
    s = AdminService.stats(platform=identity.platform)
    # Tool-usage history is owner-only (tools.history permission).
    if identity.can("tools.history"):
        tools = AdminService.top_tools(platform=identity.platform, limit=5)
        tool_lines = "\n".join(f"• {a} — {n:,}" for a, n in tools) or "—"
    else:
        tool_lines = "— (فقط برای مدیر اصلی)"
    return {
        "text": (
            "📊 <b>آمار سیستم</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"👥 کل کاربران: {s.total_users:,}\n"
            f"🟢 فعال (۲۴ ساعت): {s.active_24h:,}\n"
            f"🆕 جدید این هفته: {s.new_week:,}\n"
            f"⭐ اشتراک‌دار: {s.premium:,}\n"
            f"🚫 مسدود: {s.banned:,}\n\n"
            f"💰 موجودی کل: {s.balance_total:,} ریال\n"
            f"🧾 تراکنش‌ها: {s.tx_total:,}\n"
            f"✅ پرداخت‌های تاییدشده: {s.payments_approved:,}\n"
            f"💵 درآمد: {s.revenue:,} ریال\n"
            f"🧰 فایل‌های پردازش‌شده: {s.files_total:,}\n\n"
            f"🔝 پرمصرف‌ترین ابزارها:\n{tool_lines}"
        ),
        "markup": _markup(_rows([(_BACK_LABEL, _BACK)])),
    }


def _users_screen(identity: Identity, page: int = 0) -> dict:
    """The user-management section: canned slices plus search button."""
    from apps.users.models import UserProfile

    rows_count = UserProfile.objects.filter(platform=identity.platform).count()
    return {
        "text": (
            "👥 <b>مدیریت کاربران</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"کل کاربران ثبت‌شده: {rows_count:,}\n\n"
            "از دکمه‌های زیر استفاده کنید یا برای جستجوی آزاد دکمه «🔍 جستجو» را بزنید:"
        ),
        "markup": _markup(
            _rows(
                [("🆕 آخرین کاربران", f"{PANEL_PREFIX}users:recent")],
                [("⭐ اشتراک‌داران", f"{PANEL_PREFIX}users:premium")],
                [("🚫 مسدودان", f"{PANEL_PREFIX}users:banned")],
                [("🔍 جستجو", f"{PANEL_PREFIX}users:search")],
            )
        ),
    }


def _user_list_screen(identity: Identity, title: str, users: list[dict]) -> dict:
    """Render a page of users as buttons."""
    if not users:
        return {
            "text": f"<b>{title}</b>\n\nنتیجه‌ای پیدا نشد.",
            "markup": _markup(_rows()),
        }
    rows = [[(f"👤 {u['name'] or u['user_id']}", f"{PANEL_PREFIX}u:{u['user_id']}")] for u in users]
    return {
        "text": f"<b>{title}</b> — {len(users)} کاربر",
        "markup": _markup(_rows(*rows)),
    }


def _user_screen(identity: Identity, user_id: str) -> dict:
    """The full management view of one user."""
    try:
        snap = AdminService.snapshot(user_id=user_id, platform=identity.platform)
    except AdminError as exc:
        return {"text": f"❌ {exc}", "markup": _markup(_rows([(_BACK_LABEL, _BACK)]))}

    ban_label = "✅ آزادسازی" if snap.is_banned else "🚫 مسدودسازی"
    special_label = "➖ حذف ویژه" if snap.role == "premium" else "⭐ اعطای ویژه"

    # Special AI status
    ai_identity = AdminAuth.resolve(user_id=snap.user_id, platform=identity.platform)
    ai_label = "⚙️ غیرفعال‌سازی AI" if ai_identity.is_special_ai_enabled else "🤖 فعال‌سازی AI"
    ai_status = f"فعال ({ai_identity.special_ai_allowance:,} توکن)" if ai_identity.is_special_ai_enabled else "غیرفعال"
    if ai_identity.special_ai_expires_at:
        ai_status += f" — انقضا: {ai_identity.special_ai_expires_at.strftime('%Y-%m-%d')}"

    # Special File Access status
    file_label = "⚙️ غیرفعال‌سازی فایل" if ai_identity.special_file_expires_at else "📁 فعال‌سازی فایل"
    if ai_identity.special_file_expires_at:
        from apps.files.limits import no_expiry_sentinel
        if ai_identity.special_file_expires_at >= no_expiry_sentinel():
            file_status = "فعال (بدون انقضا)"
        else:
            file_status = f"فعال تا {ai_identity.special_file_expires_at.strftime('%Y-%m-%d')}"
    else:
        file_status = "غیرفعال"

    rows: list[list[tuple[str, str]]] = [
        [("✉️ ارسال پیام", f"{PANEL_PREFIX}u:{snap.user_id}:msg")],
        [("💰 تغییر موجودی", f"{PANEL_PREFIX}u:{snap.user_id}:bal")],
        [(ban_label, f"{PANEL_PREFIX}u:{snap.user_id}:ban")],
        [(special_label, f"{PANEL_PREFIX}u:{snap.user_id}:spec")],
        [(ai_label, f"{PANEL_PREFIX}u:{snap.user_id}:ai")],
        [(file_label, f"{PANEL_PREFIX}u:{snap.user_id}:file")],
    ]
    return {
        "text": (
            "👤 <b>اطلاعات کاربر</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"🆔 <code>{snap.user_id}</code>\n"
            f"👤 نام: {snap.name or '—'}\n"
            f"🔗 یوزرنیم: @{snap.username or '—'}\n"
            f"🎖 نقش: {snap.role}\n"
            f"🚫 وضعیت: {'مسدود' if snap.is_banned else 'فعال'}\n\n"
            f"📅 عضویت: {(snap.first_seen_at or '—')[:10]}\n"
            f"🕐 آخرین فعالیت: {(snap.last_seen_at or '—')[:10]}\n"
            f"💎 اشتراک: {snap.subscription or 'ندارد'}\n\n"
            f"🤖 AI ویژه: {ai_status}\n"
            f"📁 فایل ارتقایی: {file_status}\n\n"
            f"💰 موجودی: {snap.balance:,} ریال\n"
            f"💵 مجموع پرداخت: {snap.total_paid:,} ریال\n"
            f"🧾 تراکنش‌ها: {snap.tx_count:,}\n"
            f"🛒 خریدها: {snap.purchase_count:,}\n"
            f"🧰 فایل‌ها: {snap.file_count:,}"
        ),
        "markup": _markup(_rows(*rows)),
    }


def _admins_screen(identity: Identity) -> dict:
    """The admin-management section: roster plus the ``add admin`` button."""
    rows = AdminService.list_admins(actor=identity)
    lines = ["🛡 <b>مدیریت ادمین‌ها</b>", "━━━━━━━━━━━━━━━━━"]
    buttons: list[list[tuple[str, str]]] = []
    for row in rows:
        perms = (
            "دسترسی کامل" if row["is_main"] else (", ".join(row["permissions"]) or "بدون دسترسی")
        )
        mark = "👑" if row["is_main"] else "🛡"
        title = f"{mark} {row['name'] or row['user_id']}"
        lines.append(f"• <code>{row['user_id']}</code> — {perms}")
        buttons.append([(title, f"{PANEL_PREFIX}admins:{row['user_id']}")])
    lines += [
        "",
        "برای افزودن، شناسه عددی کاربر را در پاسخ بفرستید.",
        "دسترسی‌های هر مدیر از صفحهٔ خودش روشن/خاموش می‌شود.",
    ]
    buttons.append([("➕ افزودن مدیر", f"{PANEL_PREFIX}admins:add")])
    return {"text": "\n".join(lines), "markup": _markup(_rows(*buttons))}


def _admin_screen(identity: Identity, user_id: str) -> dict:
    """One admin: role, and every capability as a toggle button."""
    from .auth import ADMIN_PERMISSIONS

    uid = str(user_id)
    row = next((r for r in AdminService.list_admins(actor=identity) if r["user_id"] == uid), None)
    if row is None:
        return {"text": f"❌ مدیر «{uid}» پیدا نشد.", "markup": _markup(_rows())}

    granted = set(row["permissions"])
    lines = [
        "🛡 <b>دسترسی‌های مدیر</b>",
        "━━━━━━━━━━━━━━━━━",
        f"🆔 <code>{row['user_id']}</code>",
        f"👤 نام: {row['name'] or '—'}",
        f"🔗 یوزرنیم: @{row['username'] or '—'}",
        f"🎖 نقش: {row['role']}",
        f"{'دسترسی کامل (مدیر اصلی)' if row['is_main'] else ('فعال: ' + (', '.join(row['permissions']) or '—'))}",
        "",
        "دکمه‌ها را برای روشن/خاموش کردن هر دسترسی بزنید:",
    ]
    buttons: list[list[tuple[str, str]]] = []
    for key, (label, _description) in ADMIN_PERMISSIONS.items():
        mark = "✅" if key in granted else "⬜"
        buttons.append([(f"{mark} {label}", f"{PANEL_PREFIX}admins:perm:{uid}:{key}")])
    if not row["is_main"]:
        buttons.append([("🗑 حذف از مدیران", f"{PANEL_PREFIX}admins:rm:{uid}")])
    return {"text": "\n".join(lines), "markup": _markup(_rows(*buttons))}


def _handle_admin_action(
    platform: str,
    chat_id: str,
    message_id: str,
    identity: Identity,
    target: str,
    callback_query_id: str,
) -> None:
    """Route ``admins:<…>`` presses: add prompt, permission toggle, remove."""
    if target == "add":
        _arm_prompt(platform, identity.user_id, "admin_add")
        _answer(platform, callback_query_id, "شناسه عددی کاربر را بفرستید")
        _connector(platform).send_message(chat_id, "لطفاً شناسهٔ عددی کاربر را ارسال کنید.")
        return

    try:
        if target.startswith("perm:"):
            _, uid, key = target.split(":", 2)
            row = next(
                (r for r in AdminService.list_admins(actor=identity) if r["user_id"] == uid),
                None,
            )
            if row is None:
                _answer(platform, callback_query_id, "مدیر پیدا نشد.", alert=True)
                return
            granted = set(row["permissions"]) ^ {key}
            AdminService.set_admin_permissions(
                actor=identity,
                user_id=uid,
                permissions=sorted(granted),
                reason=f"تغییر دسترسی {key}",
            )
            _show(platform, chat_id, message_id, _admin_screen(identity, uid))
            _answer(platform, callback_query_id, "✅ دسترسی به‌روزرسانی شد")
            return
        if target.startswith("rm:"):
            uid = target[3:]
            AdminService.remove_admin(actor=identity, user_id=uid, reason="حذف مدیر از پنل")
            _show(platform, chat_id, message_id, _admins_screen(identity))
            _answer(platform, callback_query_id, "✅ مدیر حذف شد")
            return
        _show(platform, chat_id, message_id, _admin_screen(identity, target))
    except (AdminError, AuthorizationError) as exc:
        _answer(platform, callback_query_id, str(exc), alert=True)


def _add_admin_from_prompt(handler, identity: Identity, chat_id: str, body: str) -> None:
    """Add an admin from the typed answer of the ``add`` prompt."""
    parts = body.split()
    raw = parts[0] if parts else ""
    if not raw.isdigit():
        handler.send_message(chat_id, "❌ شناسه باید عددی باشد؛ شناسه را دوباره بفرستید.")
        _arm_prompt(handler.platform_name, identity.user_id, "admin_add")
        return
    permissions = parts[1] if len(parts) > 1 else ""
    try:
        row = AdminService.add_admin(
            actor=identity, user_id=raw, permissions=permissions, reason="افزودن مدیر از پنل"
        )
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")
        _arm_prompt(handler.platform_name, identity.user_id, "admin_add")
        return
    handler.send_message(
        chat_id,
        f"✅ مدیر {row['user_id']} اضافه شد.\n"
        f"دسترسی‌ها: {', '.join(row['permissions']) or 'بدون دسترسی'}",
    )
    _send(handler.platform_name, chat_id, _admins_screen(identity))


def _money_screen(identity: Identity) -> dict:
    """The finance section entry point."""
    s = AdminService.stats(platform=identity.platform)
    can_adjust = identity.can("wallet.adjust")
    text = (
        "💰 <b>بخش مالی</b>\n"
        "━━━━━━━━━━━━━━━━━\n"
        f"موجودی کل کاربران: {s.balance_total:,} ریال\n"
        f"درآمد تاییدشده: {s.revenue:,} ریال\n"
        f"پرداخت‌های تاییدشده: {s.payments_approved:,}\n"
        f"تراکنش‌ها: {s.tx_total:,}\n\n"
    )
    if can_adjust:
        text += (
            "برای تغییر موجودی یک کاربر، ابتدا از بخش «👥 کاربران» "
            "کاربر را پیدا کنید سپس «💰 تغییر موجودی» را بزنید."
        )
    else:
        text += "شما دسترسی تغییر موجودی ندارید؛ فقط مشاهده."
    return {"text": text, "markup": _markup(_rows())}


def _broadcast_screen(identity: Identity) -> dict:
    """The broadcast section entry point."""
    from apps.users.models import UserProfile

    count = UserProfile.objects.filter(platform=identity.platform).count()
    return {
        "text": (
            "📢 <b>پیام همگانی</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"گیرندگان تخمینی: {count:,} کاربر\n\n"
            "متن پیام را در پیام بعدی بفرستید.\n"
            "⚠️ این عملیات بازگشت‌پذیر نیست — با احتیاط ادامه دهید."
        ),
        "markup": _markup(_rows([("❌ انصراف", _BACK)])),
    }


# --- prompts ----------------------------------------------------------------

# Prompt functions are now defined above using file-backed cache (_PROMPT_CACHE).
# See _arm_prompt, _take_prompt, has_prompt, clear_all above.


# --- entry point ------------------------------------------------------------


def open_panel(*, platform: str, chat_id: str, user_id: str, message_id: str = "") -> None:
    """Render the Admin home screen for an authorized Admin.

    Args:
        platform: Platform name.
        chat_id: Chat to answer in.
        user_id: Caller id.
        message_id: Message to edit in place, when known.
    """
    identity = _identity(platform, user_id)
    if identity is None:
        _toast(platform, chat_id, "⛔️ دسترسی مدیریتی ندارید.")
        return
    _show(platform, chat_id, message_id, _home_screen(identity))


def handle_callback(
    *,
    platform: str,
    callback_data: str,
    callback_query_id: str,
    user_id: str,
    chat_id: str,
    message_id: str = "",
) -> None:
    """Route one ``apan:`` press.

    Args:
        platform: Platform the press arrived on.
        callback_data: ``apan:<token>``.
        callback_query_id: Press id used to clear the spinner.
        user_id: Presser id.
        chat_id: Chat the pressed message belongs to.
        message_id: Message to edit in place.
    """
    identity = _identity(platform, user_id)
    if identity is None:
        _answer(platform, callback_query_id, "⛔️ دسترسی مدیریتی ندارید.", alert=True)
        return

    token = callback_data[len(PANEL_PREFIX) :] if callback_data.startswith(PANEL_PREFIX) else ""

    if not token.startswith("users") and not token.startswith("u:"):
        # The search prompt belongs to the user section: leaving it ends the
        # search, otherwise the next typed message would be taken as a query.
        # Also send a cancellation notice if a search prompt was active, so the
        # stale "enter search query" message doesn't mislead the user.
        prompt_key = _prompt_key(platform, user_id)
        prompt_token = _PROMPT_CACHE.get(prompt_key) or ""
        is_search_prompt = prompt_token.startswith(SEARCH_PROMPT)
        had_prompt = _PROMPT_CACHE.has_key(prompt_key)
        _PROMPT_CACHE.delete(prompt_key)
        if had_prompt:
            if is_search_prompt:
                _connector(platform).send_message(chat_id, "❌ جستجو لغو شد.")
            else:
                _connector(platform).send_message(chat_id, "❌ عملیات لغو شد.")

    if token == "close":
        from apps.bridge.uistate import close_panel

        close_panel(platform, chat_id, message_id, user_id=user_id)
        return
    if token == "home":
        _show(platform, chat_id, message_id, _home_screen(identity))
        _answer(platform, callback_query_id, "")
        return
    if token == "stats":
        if not identity.can("statistics.view"):
            _answer(platform, callback_query_id, "⛔️ دسترسی آمار ندارید.", alert=True)
            return
        _show(platform, chat_id, message_id, _stats_screen(identity))
        _answer(platform, callback_query_id, "")
        return
    if token == "users":
        if not identity.can("users.view"):
            _answer(platform, callback_query_id, "⛔️ دسترسی کاربران ندارید.", alert=True)
            return
        _show(platform, chat_id, message_id, _users_screen(identity))
        _SEARCH.pop(f"{platform}:{user_id}", None)
        _answer(platform, callback_query_id, "")
        return
    if token == "users:search":
        if not identity.can("users.view"):
            _answer(platform, callback_query_id, "⛔️ دسترسی کاربران ندارید.", alert=True)
            return
        _arm_prompt(platform, user_id, SEARCH_PROMPT)
        _answer(platform, callback_query_id, "")
        _connector(platform).send_message(chat_id, "لطفاً عبارت جستجو را وارد کنید.")
        return
    if token.startswith("users:"):
        if not identity.can("users.view"):
            _answer(platform, callback_query_id, "⛔️ دسترسی کاربران ندارید.", alert=True)
            return
        sub = token.split(":", 1)[1]
        if sub == "search":
            # Already handled above
            return
        _show_users_slice(platform, chat_id, message_id, identity, sub)
        _arm_prompt(platform, user_id, SEARCH_PROMPT)
        _answer(platform, callback_query_id, "")
        # Don't re-send the search prompt message for pagination - user is already in search mode
        return
    if token == "money":
        if not identity.can("wallet.view"):
            _answer(platform, callback_query_id, "⛔️ دسترسی مالی ندارید.", alert=True)
            return
        _show(platform, chat_id, message_id, _money_screen(identity))
        _answer(platform, callback_query_id, "")
        return
    if token == "broadcast":
        if not identity.can("broadcast.send"):
            _answer(platform, callback_query_id, "⛔️ دسترسی پیام همگانی ندارید.", alert=True)
            return
        _show(platform, chat_id, message_id, _broadcast_screen(identity))
        _arm_prompt(platform, user_id, "broadcast")
        _answer(platform, callback_query_id, "")
        _connector(platform).send_message(chat_id, "لطفاً متن پیام همگانی را ارسال کنید.")
        return
    if token == "admins" or token.startswith("admins:"):
        if not identity.can("admins.manage"):
            _answer(
                platform,
                callback_query_id,
                "⛔️ مدیریت ادمین‌ها فقط برای مدیر اصلی (مالک) است.",
                alert=True,
            )
            return
        rest = token[len("admins") :].lstrip(":")
        if not rest:
            _show(platform, chat_id, message_id, _admins_screen(identity))
            _answer(platform, callback_query_id, "")
            return
        _handle_admin_action(platform, chat_id, message_id, identity, rest, callback_query_id)
        return
    if token.startswith("u:"):
        _handle_user_action(platform, chat_id, message_id, identity, token[2:], callback_query_id)
        return
    _answer(platform, callback_query_id, "بخش نامعتبر است.", alert=True)


def handle_text(handler, chat_id: str, user_id: str, text: str) -> bool:
    """Handle the next text message when a prompt is armed.

    Args:
        handler: Command handler used to reply.
        chat_id: Chat id.
        user_id: Caller id.
        text: The message text.

    Returns:
        ``True`` when the message consumed an armed prompt. ``False`` when no
        prompt was armed, or when a search prompt received a reply-keyboard
        label — navigation then stays with the menu handlers.
    """
    token = _take_prompt(handler.platform_name, user_id)
    if token is None:
        return False
    if token.startswith(SEARCH_PROMPT) and is_reply_key_label(text):
        # A reply-keyboard press is navigation, never a query: hand it back to
        # the menu handlers and keep the search prompt armed.
        _arm_prompt(handler.platform_name, user_id, token)
        return False
    identity = _identity(handler.platform_name, user_id)
    if identity is None:
        handler.send_message(chat_id, "⛔️ دسترسی مدیریتی ندارید.")
        return True

    body = (text or "").strip()
    if not body:
        handler.send_message(chat_id, "❌ متن خالی است.")
        if token.startswith(SEARCH_PROMPT):
            # A typo is not a cancel — the Admin keeps the search prompt.
            _arm_prompt(handler.platform_name, user_id, token)
        return True

    if token == "broadcast":
        _run_broadcast(handler, identity, chat_id, body)
        return True
    if token == "admin_add":
        _add_admin_from_prompt(handler, identity, chat_id, body)
        return True
    if token.startswith(SEARCH_PROMPT):
        if not identity.can("users.view"):
            handler.send_message(chat_id, "⛔️ دسترسی کاربران ندارید.")
            return True
        _show_users_slice(handler.platform_name, chat_id, "", identity, body, as_message=True)
        _arm_prompt(handler.platform_name, user_id, token)
        return True
    if token.startswith("bal:"):
        _apply_balance(handler, identity, chat_id, token[4:], body)
        return True
    if token.startswith("msg:"):
        _send_user_message(handler, identity, chat_id, token[4:], body)
        return True
    if token.startswith("reason:"):
        _finish_reasoned_action(handler, identity, chat_id, token[7:], body)
        return True
    if token.startswith("ai_enable:"):
        _handle_ai_enable(handler, identity, chat_id, token[10:], body)
        return True
    if token.startswith("file_enable:"):
        _handle_file_enable(handler, identity, chat_id, token[12:], body)
        return True
    handler.send_message(chat_id, "❌ عملیات نامعتبر است.")
    return True


# --- handlers ---------------------------------------------------------------


def _show_users_slice(
    platform: str,
    chat_id: str,
    message_id: str,
    identity: Identity,
    query: str,
    *,
    as_message: bool = False,
) -> None:
    """Render a user list for ``query`` (or a canned slice)."""
    titles = {"recent": "🆕 آخرین کاربران", "premium": "⭐ اشتراک‌داران", "banned": "🚫 مسدودان"}
    if query in titles:
        users = _canned_users(identity, query)
        screen = _user_list_screen(identity, titles[query], users)
    else:
        users = AdminService.search_users(query=query, platform=identity.platform)
        screen = _user_list_screen(identity, f"🔍 نتایج «{query}»", users)
    if as_message:
        _send(platform, chat_id, screen)
    else:
        _show(platform, chat_id, message_id, screen)


def _canned_users(identity: Identity, kind: str) -> list[dict]:
    """Return a canned user slice (recent / premium / banned)."""
    from apps.users.models import UserProfile

    qs = UserProfile.objects.filter(platform=identity.platform).order_by("-last_seen_at")
    if kind == "premium":
        from apps.subscriptions.models import Subscription

        # Mirrors ``Subscription.is_valid``: active, and either perpetual
        # (``expires_at`` is NULL) or still inside its window. A NULL expiry
        # never matched ``expires_at__gt`` and silently hid those users.
        now = timezone.now()
        now_ids = list(
            Subscription.objects.filter(platform=identity.platform, is_active=True)
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .values_list("user_id", flat=True)[:20]
        )
        qs = qs.filter(user_id__in=now_ids)
    elif kind == "banned":
        qs = qs.filter(is_banned=True)
    return [
        {
            "user_id": r.user_id,
            "name": r.display_name,
            "username": r.username or "",
            "role": AdminAuth.resolve(user_id=r.user_id, platform=identity.platform).role,
            "is_banned": bool(r.is_banned),
        }
        for r in qs[:USERS_PER_PAGE]
    ]


def _handle_user_action(
    platform: str,
    chat_id: str,
    message_id: str,
    identity: Identity,
    target: str,
    callback_query_id: str,
) -> None:
    """Route ``u:<user_id>[:<action>]`` presses."""
    parts = target.split(":", 1)
    uid = parts[0]
    action = parts[1] if len(parts) > 1 else ""

    if not action:
        _show(platform, chat_id, message_id, _user_screen(identity, uid))
        return
    if action == "msg":
        if not identity.can("users.message"):
            _answer(platform, callback_query_id, "⛔️ دسترسی پیام ندارید.", alert=True)
            return
        _arm_prompt(platform, identity.user_id, f"msg:{uid}")
        _answer(platform, callback_query_id, "متن پیام را بفرستید")
        _connector(platform).send_message(chat_id, "لطفاً متن پیام را ارسال کنید.")
        return
    if action == "bal":
        if not identity.can("wallet.adjust"):
            _answer(platform, callback_query_id, "⛔️ دسترسی تغییر موجودی ندارید.", alert=True)
            return
        _arm_prompt(platform, identity.user_id, f"bal:{uid}")
        _answer(platform, callback_query_id, "مبلغ را بفرستید (مثلاً 50000 یا -50000)")
        _connector(platform).send_message(chat_id, "لطفاً مبلغ تغییر موجودی را وارد کنید (مثلاً 50000 یا -50000):")
        return
    if action == "ban":
        if not identity.can("users.manage"):
            _answer(platform, callback_query_id, "⛔️ دسترسی مدیریت کاربران ندارید.", alert=True)
            return
        _arm_prompt(platform, identity.user_id, f"reason:ban:{uid}")
        _answer(platform, callback_query_id, "دلیل مسدودسازی را بفرستید")
        _connector(platform).send_message(chat_id, "لطفاً دلیل مسدودسازی را ارسال کنید.")
        return
    if action == "spec":
        if not identity.can("users.manage"):
            _answer(platform, callback_query_id, "⛔️ دسترسی مدیریت کاربران ندارید.", alert=True)
            return
        _arm_prompt(platform, identity.user_id, f"reason:spec:{uid}")
        _answer(platform, callback_query_id, "دلیل تغییر وضعیت ویژه را بفرستید")
        _connector(platform).send_message(chat_id, "لطفاً دلیل تغییر وضعیت ویژه را ارسال کنید.")
        return
    if action == "ai":
        if not identity.can("users.manage"):
            _answer(platform, callback_query_id, "⛔️ دسترسی مدیریت کاربران ندارید.", alert=True)
            return
        ai_identity = AdminAuth.resolve(user_id=uid, platform=identity.platform)
        if ai_identity.is_special_ai_enabled:
            # Disable AI
            _arm_prompt(platform, identity.user_id, f"reason:ai_disable:{uid}")
            _answer(platform, callback_query_id, "دلیل غیرفعال‌سازی AI را بفرستید")
            _connector(platform).send_message(chat_id, "لطفاً دلیل غیرفعال‌سازی هوش مصنوعی ویژه را ارسال کنید.")
        else:
            # Enable AI - ask for allowance and expiry
            _arm_prompt(platform, identity.user_id, f"ai_enable:{uid}")
            _answer(platform, callback_query_id, "مجوز AI را تنظیم کنید")
            _connector(platform).send_message(
                chat_id,
                "لطفاً معاونت هوش مصنوعی و روزهای انقضا را وارد کنید:\n"
                "فرمت: <code>معاونت روزها</code> (مثال: <code>100000 30</code>)\n"
                "برای بدون انقضا، روزها را خالی بگذارید یا 0 بنویسید."
            )
        return
    if action == "file":
        if not identity.can("users.manage"):
            _answer(platform, callback_query_id, "⛔️ دسترسی مدیریت کاربران ندارید.", alert=True)
            return
        ai_identity = AdminAuth.resolve(user_id=uid, platform=identity.platform)
        if ai_identity.special_file_expires_at:
            # Disable file access
            _arm_prompt(platform, identity.user_id, f"reason:file_disable:{uid}")
            _answer(platform, callback_query_id, "دلیل غیرفعال‌سازی فایل را بفرستید")
            _connector(platform).send_message(chat_id, "لطفاً دلیل غیرفعال‌سازی دسترسی فایل ارتقایی را ارسال کنید.")
        else:
            # Enable file access - ask for expiry
            _arm_prompt(platform, identity.user_id, f"file_enable:{uid}")
            _answer(platform, callback_query_id, "دسترسی فایل را تنظیم کنید")
            _connector(platform).send_message(
                chat_id,
                "لطفاً روزهای انقضای دسترسی فایل ارتقایی را وارد کنید:\n"
                "مثال: <code>30</code> (برای ۳۰ روز)\n"
                "برای بدون انقضا، خالی بگذارید یا 0 بنویسید."
            )
        return
    _answer(platform, callback_query_id, "عملیات نامعتبر است.", alert=True)


def _finish_reasoned_action(
    handler, identity: Identity, chat_id: str, target: str, reason: str
) -> None:
    """Run a ban/special mutation after the reason prompt."""
    action, _, rest = target.partition(":")
    try:
        if action == "ban":
            from apps.users.models import UserProfile

            banned = (
                UserProfile.objects.filter(platform=identity.platform, user_id=rest)
                .values_list("is_banned", flat=True)
                .first()
            )
            AdminService.set_ban(
                actor=identity, user_id=rest, banned=not bool(banned), reason=reason
            )
            handler.send_message(chat_id, "✅ وضعیت کاربر به‌روزرسانی شد.")
        elif action == "spec":
            role = AdminAuth.resolve(user_id=rest, platform=identity.platform).role
            AdminService.set_special_designation(
                actor=identity, user_id=rest, special=(role != "premium"), reason=reason
            )
            handler.send_message(chat_id, "✅ وضعیت ویژه کاربر به‌روزرسانی شد.")
        elif action == "ai_disable":
            AdminService.set_special_ai(
                actor=identity,
                user_id=rest,
                enabled=False,
                allowance=0,
                expires_in_days=None,
                reason=reason,
            )
            handler.send_message(chat_id, "✅ هوش مصنوعی ویژه غیرفعال شد.")
        elif action == "file_disable":
            AdminService.set_special_file_access(
                actor=identity,
                user_id=rest,
                enabled=False,
                expires_in_days=None,
                reason=reason,
            )
            handler.send_message(chat_id, "✅ دسترسی فایل ارتقایی غیرفعال شد.")
        elif action == "ai_enable":
            # rest is "uid:allowance:expires_in_days"
            parts = rest.split(":")
            if len(parts) >= 3:
                uid = parts[0]
                allowance = int(parts[1])
                expires_in_days = int(parts[2]) if parts[2] != "0" else None
                AdminService.set_special_ai(
                    actor=identity,
                    user_id=uid,
                    enabled=True,
                    allowance=allowance,
                    expires_in_days=expires_in_days,
                    reason=reason,
                )
                handler.send_message(chat_id, "✅ هوش مصنوعی ویژه فعال شد.")
            else:
                handler.send_message(chat_id, "❌ پارامترهای نامعتبر.")
        elif action == "file_enable":
            # rest is "uid:expires_in_days"
            parts = rest.split(":")
            if len(parts) >= 2:
                uid = parts[0]
                expires_in_days = int(parts[1]) if parts[1] != "0" else None
                AdminService.set_special_file_access(
                    actor=identity,
                    user_id=uid,
                    enabled=True,
                    expires_in_days=expires_in_days,
                    reason=reason,
                )
                handler.send_message(chat_id, "✅ دسترسی فایل ارتقایی فعال شد.")
            else:
                handler.send_message(chat_id, "❌ پارامترهای نامعتبر.")
        else:
            handler.send_message(chat_id, "❌ عملیات نامعتبر است.")
    except (AdminError, AuthorizationError) as exc:
        handler.send_message(chat_id, f"❌ {exc}")


def _handle_ai_enable(handler, identity: Identity, chat_id: str, uid: str, body: str) -> None:
    """Parse allowance and expiry for AI enable, then ask for reason."""
    parts = body.split()
    if not parts:
        handler.send_message(chat_id, "❌ معاونت الزامی است. فرمت: <code>معاونت روزها</code>")
        _arm_prompt(handler.platform_name, identity.user_id, f"ai_enable:{uid}")
        return
    try:
        allowance = int(parts[0])
        if allowance < 0:
            raise ValueError
    except ValueError:
        handler.send_message(chat_id, "❌ معاونت باید عددی غیرمنفی باشد.")
        _arm_prompt(handler.platform_name, identity.user_id, f"ai_enable:{uid}")
        return
    expires_in_days = None
    if len(parts) > 1:
        try:
            days = int(parts[1])
            if days > 0:
                expires_in_days = days
        except ValueError:
            handler.send_message(chat_id, "❌ روزها باید عدد باشد.")
            _arm_prompt(handler.platform_name, identity.user_id, f"ai_enable:{uid}")
            return
    _arm_prompt(handler.platform_name, identity.user_id, f"reason:ai_enable:{uid}:{allowance}:{expires_in_days or 0}")
    handler.send_message(chat_id, "دلیل فعال‌سازی AI را بفرستید (اجباری):")


def _handle_file_enable(handler, identity: Identity, chat_id: str, uid: str, body: str) -> None:
    """Parse expiry for file enable, then ask for reason."""
    body = body.strip()
    expires_in_days = None
    if body:
        try:
            days = int(body)
            if days > 0:
                expires_in_days = days
        except ValueError:
            handler.send_message(chat_id, "❌ روزها باید عدد باشد.")
            _arm_prompt(handler.platform_name, identity.user_id, f"file_enable:{uid}")
            return
    _arm_prompt(handler.platform_name, identity.user_id, f"reason:file_enable:{uid}:{expires_in_days or 0}")
    handler.send_message(chat_id, "دلیل فعال‌سازی دسترسی فایل را بفرستید (اجباری):")


def _apply_balance(handler, identity: Identity, chat_id: str, uid: str, body: str) -> None:
    """Apply a balance adjustment from the prompt."""
    try:
        amount = int(body.replace(",", "").strip())
    except ValueError:
        handler.send_message(chat_id, "❌ مبلغ باید عدد باشد (مثلاً 50000 یا -50000).")
        return
    _arm_prompt(handler.platform_name, identity.user_id, f"reason:bal:{uid}:{amount}")
    handler.send_message(chat_id, "دلیل این تغییر را بفرستید (اجباری):")


def _send_user_message(handler, identity: Identity, chat_id: str, uid: str, body: str) -> None:
    """Send one message to a user."""
    from apps.platforms.registry import get_connector

    try:
        get_connector(identity.platform).send_message(str(uid), body)
        handler.send_message(chat_id, "✅ پیام ارسال شد.")
    except Exception:
        logger.exception("Admin message to %s failed", uid)
        handler.send_message(chat_id, "⚠️ ارسال پیام ممکن نشد.")


def _run_broadcast(handler, identity: Identity, chat_id: str, body: str) -> None:
    """Run a broadcast through the existing shared service."""
    from apps.adminpanel.broadcast import broadcast

    sent, failed = broadcast(platform=identity.platform, text=body, admin_id=identity.user_id)
    handler.send_message(
        chat_id,
        f"📢 پیام همگانی ارسال شد.\nموفق: {sent}\nناموفق: {failed}",
    )


# --- plumbing ---------------------------------------------------------------


def _identity(platform: str, user_id: str) -> Identity | None:
    """Resolve the identity, or ``None`` when the caller is not staff."""
    identity = AdminAuth.resolve(user_id=str(user_id), platform=platform)
    return identity if identity.is_staff else None


def _connector(platform: str):
    """Return the platform connector."""
    from apps.platforms.registry import get_connector

    return get_connector(platform)


def _send(platform: str, chat_id: str, screen: dict) -> None:
    """Send a screen as a new message."""
    try:
        _connector(platform).send_inline_keyboard(
            str(chat_id), screen["text"], screen["markup"].get("inline_keyboard", [])
        )
    except Exception:  # pragma: no cover - transport failure is cosmetic
        logger.exception("Could not send admin screen")


def _show(platform: str, chat_id: str, message_id: str, screen: dict) -> None:
    """Show a screen, editing in place when possible."""
    if message_id and str(message_id).isdigit():
        try:
            _connector(platform).edit_message_text(
                str(chat_id), int(message_id), screen["text"], screen["markup"]
            )
            return
        except Exception:
            logger.debug("Edit failed; sending a new message")
    _send(platform, chat_id, screen)


def _answer(platform: str, callback_query_id: str, text: str, *, alert: bool = False) -> None:
    """Acknowledge a press (best effort)."""
    if not callback_query_id:
        return
    try:
        _connector(platform).answer_callback_query(callback_query_id, text, show_alert=alert)
    except Exception:  # pragma: no cover - toast is cosmetic
        logger.debug("Could not answer callback")


def _toast(platform: str, chat_id: str, text: str) -> None:
    """Send a plain message."""
    try:
        _connector(platform).send_message(str(chat_id), text)
    except Exception:  # pragma: no cover
        logger.debug("Could not send toast")


def register() -> None:
    """Bind the ``apan:`` prefix to :func:`handle_callback` (idempotent)."""
    register_callback(PANEL_PREFIX, handle_callback)


register()


__all__ = [
    "PANEL_PREFIX",
    "clear_all",
    "handle_callback",
    "handle_text",
    "has_prompt",
    "open_panel",
]

"""A minimal Telegram Mini App.

Telegram opens the page in an in-app browser and passes an ``initData`` query
string that is signed with the bot token. The signature is verified here so the
page can trust the user's identity instead of trusting the client.

Two pieces:

* :func:`verify_init_data` — HMAC validation of the signed payload;
* :func:`mini_app_html` — a tiny Persian page listing the subscription plans.
"""

from __future__ import annotations

import hashlib
import hmac
import json


class MiniAppError(Exception):
    """Raised when Telegram's initData cannot be trusted."""


def verify_init_data(init_data: str, token: str) -> dict:
    """Validate Telegram's signed ``initData`` and return the user.

    Telegram builds the signature as
    ``HMAC_SHA256(key="SHA256(bot_token)", msg=check_string)`` over every field
    except ``hash`` and ``signature``.

    Args:
        init_data: The raw query string Telegram appends to the page URL.
        token: The bot token.

    Returns:
        The parsed ``user`` object.

    Raises:
        MiniAppError: If the signature is missing or does not match.
    """
    if not token:
        raise MiniAppError("توکن ربات تنظیم نشده است.")

    # Telegram signs the *raw* (still URL-encoded) values, so the check string is
    # built from the original key=value pairs, not from decoded ones.
    raw = {}
    for chunk in (init_data or "").split("&"):
        if "=" not in chunk:
            continue
        key, _, value = chunk.partition("=")
        raw[key] = value
    received = raw.pop("hash", "")
    raw.pop("signature", None)
    if not received:
        raise MiniAppError("امضای داده دریافت نشد.")

    check_string = "\n".join(f"{k}={raw[k]}" for k in sorted(raw))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        raise MiniAppError("امضای داده معتبر نیست.")
    # ``unquote_plus`` (not ``unquote``): a space is encoded as ``+`` by
    # ``urlencode``, so a plain ``unquote`` would leave ``+`` in place and the
    # JSON below would fail to parse. Malformed payloads must surface as a
    # 403, not an unhandled 500.
    from urllib.parse import unquote_plus

    try:
        user = json.loads(unquote_plus(raw.get("user", "{}")))
    except ValueError as exc:
        raise MiniAppError("داده کاربر نامعتبر است.") from exc
    if not isinstance(user, dict) or not user.get("id"):
        raise MiniAppError("داده کاربر نامعتبر است.")
    return user


def mini_app_html(plans: list[dict] | None = None) -> str:
    """Render the Mini App page.

    Args:
        plans: ``[{"title": str, "price": int, "code": str}, ...]``.

    Returns:
        A self-contained HTML document (no external assets).
    """
    rows = (
        "".join(
            f"<li><b>{p.get('title', '')}</b> — {int(p.get('price', 0)):,} ریال "
            f"<code>{p.get('code', '')}</code></li>"
            for p in (plans or [])
        )
        or "<li>هنوز پلنی ثبت نشده است.</li>"
    )
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>نویدیا — پلن‌ها</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    body {{ font-family: system-ui, sans-serif; background:#0f172a; color:#e2e8f0;
           margin:0; padding:24px; }}
    h1 {{ font-size:20px; }}
    ul {{ list-style:none; padding:0; }}
    li {{ background:#1e293b; border-radius:12px; padding:14px; margin-bottom:10px; }}
    code {{ background:#334155; padding:2px 6px; border-radius:6px; font-size:12px; }}
    button {{ width:100%; padding:14px; border:0; border-radius:12px;
              background:#2563eb; color:#fff; font-size:16px; margin-top:12px; }}
  </style>
</head>
<body>
  <h1>📦 پلن‌های اشتراک</h1>
  <ul>{rows}</ul>
  <button onclick="window.Telegram.WebApp.close()">بستن</button>
  <script>
    const tg = window.Telegram.WebApp;
    tg.ready();
    tg.expand();
  </script>
</body>
</html>"""

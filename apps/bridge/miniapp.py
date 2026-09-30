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
from urllib.parse import parse_qsl, unquote, unquote_plus


class MiniAppError(Exception):
    """Raised when Telegram's initData cannot be trusted."""


def _split_raw(init_data: str) -> dict[str, str]:
    """Split ``initData`` into pairs exactly as they arrived on the wire.

    Args:
        init_data: The raw query string Telegram appends to the page URL.

    Returns:
        ``{key: value}`` with values still percent-encoded.
    """
    raw: dict[str, str] = {}
    for chunk in (init_data or "").split("&"):
        if "=" not in chunk:
            continue
        key, _, value = chunk.partition("=")
        raw[key] = value
    return raw


def _check_strings(init_data: str) -> list[tuple[str, dict[str, str]]]:
    """Build every data-check-string Telegram could have signed.

    The Bot API defines the check string as ``key=<value>`` pairs sorted
    alphabetically, but leaves two details to the client: whether the values
    are used decoded (``parse_qsl`` — the common case, because the HMAC is
    computed before the string is url-encoded) or still percent-encoded as
    they arrive, and whether the newer Ed25519 ``signature`` field belongs to
    it (the documented third-party variant explicitly drops it). Signing the
    wrong flavour is invisible to Telegram and surfaces to the user as
    «امضای داده معتبر نیست», so every documented flavour is accepted here.
    This does not weaken the check: each candidate is an HMAC keyed with the
    bot token, so forging any of them still requires the token itself.

    Args:
        init_data: The raw query string Telegram appends to the page URL.

    Returns:
        ``(data-check-string, fields)`` pairs in the order they are tried,
        deduplicated. ``fields`` is the map the pair was built from, so the
        ``user`` JSON can be read back from whichever candidate matched.
    """
    raw = _split_raw(init_data)
    try:
        decoded = dict(parse_qsl(init_data, keep_blank_values=True))
    except ValueError as exc:  # malformed percent-escapes
        raise MiniAppError("امضای داده قابل پارس نیست.") from exc
    percent_only = {k: unquote(v) for k, v in raw.items()}

    pairs: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    for fields in (decoded, percent_only, raw):
        for excluded in (("hash", "signature"), ("hash",)):
            kept = {k: v for k, v in fields.items() if k not in excluded}
            check_string = "\n".join(f"{k}={v}" for k, v in sorted(kept.items()))
            if check_string not in seen:
                seen.add(check_string)
                pairs.append((check_string, kept))
    return pairs


def _parse_user(value: str) -> dict:
    """Read the ``user`` object out of the field the signature covered.

    Args:
        value: The ``user`` field, decoded or still percent-encoded.

    Returns:
        The parsed ``user`` object.

    Raises:
        MiniAppError: If the value is not a user object with an ``id``.
    """
    user = None
    # ``unquote_plus`` first: a space is encoded as ``+`` by ``urlencode``.
    # Malformed payloads must surface as a 403, not an unhandled 500.
    for candidate in (value, unquote_plus(value), unquote(value)):
        try:
            user = json.loads(candidate)
        except ValueError:
            continue
        break
    if not isinstance(user, dict) or not user.get("id"):
        raise MiniAppError("داده کاربر نامعتبر است.")
    return user


def verify_init_data(init_data: str, token: str) -> dict:
    """Validate Telegram's signed ``initData`` and return the user.

    Telegram builds the signature as
    ``HMAC_SHA256(key="WebAppData", msg=bot_token)`` → secret key, then
    ``HMAC_SHA256(key=secret, msg=data-check-string)`` → ``hash``.

    Args:
        init_data: The raw query string Telegram appends to the page URL.
        token: The bot token.

    Returns:
        The parsed ``user`` object.

    Raises:
        MiniAppError: If the token, the signature or the user is unusable.
    """
    if not token:
        raise MiniAppError("توکن ربات تنظیم نشده است.")

    received = _split_raw(init_data).get("hash", "")
    if not received:
        raise MiniAppError("امضای داده دریافت نشد.")

    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    matched: dict[str, str] | None = None
    for check_string, fields in _check_strings(init_data):
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, received):
            matched = fields
            break
    if matched is None:
        raise MiniAppError("امضای داده معتبر نیست.")

    return _parse_user(matched.get("user", ""))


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

"""Keep Telegram's HTML parser from rejecting our own copy.

Telegram's ``parse_mode="HTML"`` accepts a small tag vocabulary. Anything else
between angle brackets — most often a usage placeholder such as ``<شناسه>`` or
``<user_id>`` — makes the *whole* message fail with::

    400 Bad Request: can't parse entities: Unsupported start tag "شناسه"

:func:`sanitize_html` keeps the whitelisted tags verbatim (so ``<b>`` still
renders bold) and escapes every other ``<``/``>`` pair, which turns a rejected
message into literal text the user can still read.
"""

from __future__ import annotations

import re

#: Tags Telegram's HTML style accepts, plus the ``href``-bearing ``<a>``.
ALLOWED_TAGS = {"b", "i", "u", "s", "code", "pre", "a", "tg-spoiler", "blockquote"}

#: ``<tag ...>`` / ``</tag>`` up to the end of the line, a stray ``<``, or text.
_TOKEN_RE = re.compile(r"<[^\n>]*>|<|[^<]+")

#: Strictly-formed opening/closing tags; ``< b >`` and ``<broken`` must not pass.
_OPEN_RE = re.compile(r"<(?P<name>[a-zA-Z][\w-]*)(?:\s+[^<>\s][^<>]*)?>")
_CLOSE_RE = re.compile(r"</(?P<name>[a-zA-Z][\w-]*)\s*>")

#: ``<a>`` is only valid to Telegram when it carries an href.
_HREF_RE = re.compile(r"\bhref\s*=", re.IGNORECASE)


def _is_allowed(token: str) -> bool:
    """Whether ``token`` is a tag Telegram will parse happily.

    Args:
        token: A complete ``<...>`` slice of the message.

    Returns:
        ``True`` for whitelisted tags (``<a>`` additionally needs ``href``).
    """
    closing = _CLOSE_RE.fullmatch(token)
    if closing:
        return closing.group("name").lower() in ALLOWED_TAGS
    opening = _OPEN_RE.fullmatch(token)
    if not opening:
        return False
    name = opening.group("name").lower()
    if name not in ALLOWED_TAGS:
        return False
    if name == "a":
        return bool(_HREF_RE.search(token))
    return True


def _escape(token: str) -> str:
    """Turn a non-whitelisted token into inert literal text."""
    return token.replace("<", "&lt;").replace(">", "&gt;")


def _transform(text: str) -> tuple[str, list[str]]:
    """Escape ``text`` and report the tokens that needed it.

    Args:
        text: Message body about to be sent with ``parse_mode="HTML"``.

    Returns:
        ``(safe_text, offending_tokens)`` — the second item is empty when the
        message was already safe.
    """
    offenders: list[str] = []

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if not token.startswith("<"):
            return token  # ordinary text
        if len(token) > 1 and token.endswith(">"):
            if _is_allowed(token):
                return token
            offenders.append(token)
            return _escape(token)
        # A lone "<" with no ">" on the line: Telegram rejects it too.
        offenders.append(token)
        return _escape(token)

    return _TOKEN_RE.sub(repl, text), offenders


def sanitize_html(text: str) -> str:
    """Escape everything Telegram would refuse, keeping ``<b>`` and friends.

    Args:
        text: Raw message body.

    Returns:
        The body with non-whitelisted ``<``/``>`` replaced by entities.
    """
    return _transform(str(text))[0]


def find_unsafe_tags(text: str) -> list[str]:
    """List the tokens Telegram would reject.

    Args:
        text: Raw message body.

    Returns:
        The offending ``<...>`` slices, in order of appearance.
    """
    return _transform(str(text))[1]

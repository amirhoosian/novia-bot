"""Register (or inspect) the Telegram webhook URL.

Usage::

    python manage.py register_telegram_webhook <public_url>
    python manage.py register_telegram_webhook <public_url> --drop-pending
    python manage.py register_telegram_webhook --status

``<public_url>`` is the tunnel or domain origin, e.g.
``https://example.com`` — the webhook path is appended automatically.

Telegram only accepts **HTTPS** URLs on a real certificate, so a local
``runserver`` cannot receive updates; use a tunnel (Cloudflare, ngrok, …) when
testing. ``--status`` is safe to run without a reachable public URL.
"""

from __future__ import annotations

import os

import requests
from django.core.management.base import BaseCommand, CommandError

WEBHOOK_PATH = "/api/v1/bridge/webhooks/telegram/"


class Command(BaseCommand):
    help = "Register (or inspect) the Telegram webhook URL."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "public_url",
            nargs="?",
            help="Tunnel or domain origin, e.g. https://example.com",
        )
        parser.add_argument(
            "--drop-pending",
            action="store_true",
            help="Drop updates that accumulated while the webhook was down",
        )
        parser.add_argument(
            "--status",
            action="store_true",
            help="Only print the currently registered webhook",
        )
        parser.add_argument(
            "--delete",
            action="store_true",
            help="Remove the webhook and switch back to getUpdates polling",
        )

    def handle(self, *args: object, **options: object) -> None:
        """Register, delete or inspect the Telegram webhook.

        Raises:
            CommandError: If the token is missing or Telegram rejects the call.
        """
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise CommandError("TELEGRAM_BOT_TOKEN is not set. Get one from @BotFather.")
        api_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
        api = f"{api_base}/bot{token}"

        if options["delete"]:
            payload = self._call(
                requests.post,
                f"{api}/deleteWebhook",
                {"drop_pending_updates": bool(options["drop_pending"])},
            )
            if not payload.get("ok"):
                raise CommandError(f"Telegram rejected deleteWebhook: {payload}")
            self.stdout.write(self.style.SUCCESS("Webhook deleted."))
            self._status(api)
            return

        if options["status"] or not options["public_url"]:
            self._status(api)
            if not options["public_url"]:
                return

        url = self._normalize(str(options["public_url"]))
        body: dict = {
            "url": url,
            "drop_pending_updates": bool(options["drop_pending"]),
        }
        secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        if secret:
            # Telegram accepts only A-Z a-z 0-9 _ - here, max 256 chars.
            safe = "".join(c for c in secret if c.isalnum() or c in "_-")[:256]
            if safe:
                body["secret_token"] = safe

        payload = self._call(requests.post, f"{api}/setWebhook", body)
        if not payload.get("ok"):
            raise CommandError(f"Telegram rejected the webhook: {payload}")
        self.stdout.write(self.style.SUCCESS(f"Webhook registered: {url}"))
        if secret and body.get("secret_token"):
            self.stdout.write(f"Secret token attached ({len(body['secret_token'])} chars).")
        if options["drop_pending"]:
            self.stdout.write("Pending updates dropped.")
        self._status(api)

    @staticmethod
    def _call(method, url: str, body: dict) -> dict:
        """POST and return the decoded JSON, tolerating transport errors.

        Args:
            method: The ``requests.post`` callable.
            url: Full API URL.
            body: JSON payload.

        Returns:
            The decoded response (empty dict on network failure).

        Raises:
            CommandError: If the HTTP call itself failed.
        """
        try:
            resp = method(url, json=body, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            raise CommandError(f"Could not reach the Telegram API: {exc}") from exc

    @staticmethod
    def _normalize(public_url: str) -> str:
        """Append the webhook path when only the origin was given.

        Args:
            public_url: Origin or full webhook URL.

        Returns:
            The complete webhook URL.
        """
        origin = public_url.rstrip("/")
        suffix = WEBHOOK_PATH.rstrip("/")
        if origin.endswith(suffix):
            return origin + "/"
        return origin + WEBHOOK_PATH

    def _status(self, api: str) -> None:
        """Print the current webhook state (never fails the command).

        Args:
            api: ``https://api.telegram.org/bot<token>`` base.
        """
        try:
            resp = requests.get(f"{api}/getWebhookInfo", timeout=15)
            result = resp.json().get("result", {})
        except Exception as exc:  # pragma: no cover - network hiccup
            self.stdout.write(self.style.WARNING(f"Could not read webhook info: {exc}"))
            return
        self.stdout.write(f"Current webhook: {result.get('url') or '(none)'}")
        self.stdout.write(f"Pending updates: {result.get('pending_update_count', 0)}")
        if result.get("last_error_message"):
            self.stdout.write(self.style.WARNING(f"Last error: {result['last_error_message']}"))

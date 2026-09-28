"""Management command to (re-)register the Bale webhook.

Usage:
    python manage.py register_webhook <public_url>
    python manage.py register_webhook <public_url> --drop-pending
    python manage.py register_webhook --status

``<public_url>`` is the tunnel or domain origin, e.g.
``https://xxx.run.pinggy-free.link`` — the webhook path is appended
automatically. Use ``--drop-pending`` to clear updates that accumulated
while the webhook was unreachable.
"""

import requests
from django.core.management.base import BaseCommand, CommandError

WEBHOOK_PATH = "/api/v1/bridge/webhooks/bale/"


class Command(BaseCommand):
    help = "Register (or inspect) the Bale webhook URL."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "public_url",
            nargs="?",
            help="Tunnel or domain origin, e.g. https://xxx.run.pinggy-free.link",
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

    def handle(self, *args: object, **options: object) -> None:
        import os

        token = os.getenv("BALE_BOT_TOKEN", "").strip()
        if not token:
            raise CommandError("BALE_BOT_TOKEN is not set.")
        api_base = os.getenv("BALE_API_BASE", "https://tapi.bale.ai/").rstrip("/")

        if options["status"] or not options["public_url"]:
            self._status(api_base, token)
            if not options["public_url"]:
                return

        url = self._normalize(str(options["public_url"]))
        register = requests.post(
            f"{api_base}/bot{token}/setWebhook",
            json={"url": url, "drop_pending_updates": bool(options["drop_pending"])},
            timeout=30,
        )
        register.raise_for_status()
        payload = register.json()
        if not payload.get("ok"):
            raise CommandError(f"Bale rejected the webhook: {payload}")
        self.stdout.write(self.style.SUCCESS(f"Webhook registered: {url}"))
        if options["drop_pending"]:
            self.stdout.write("Pending updates dropped.")
        self._status(api_base, token)

    @staticmethod
    def _normalize(public_url: str) -> str:
        """Append the webhook path when only the origin was given."""
        origin = public_url.rstrip("/")
        suffix = WEBHOOK_PATH.rstrip("/")
        if origin.endswith(suffix):
            return origin + "/"
        return origin + WEBHOOK_PATH

    def _status(self, api_base: str, token: str) -> None:
        """Print the currently registered webhook (best effort)."""
        try:
            resp = requests.get(f"{api_base}/bot{token}/getWebhookInfo", timeout=15).json()
            result = resp.get("result", {})
            pending = result.get("pending_update_count", 0)
            url = result.get("url", "")
            self.stdout.write(f"Current webhook: {url or '(none)'}")
            self.stdout.write(f"Pending updates: {pending}")
        except Exception as exc:  # status display must not fail the command
            self.stdout.write(self.style.WARNING(f"Could not read webhook info: {exc}"))

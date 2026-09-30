"""Diagnose the Telegram setup in one command.

    python manage.py telegram_doctor

Checks, in order: the token is set, the API is reachable from this host, the
token is valid, the webhook is registered, and the bot is switched on. Each
check prints OK/FAIL with an actionable hint, because "the buttons don't work"
is otherwise very hard to trace.
"""

from __future__ import annotations

import os
import socket

import requests
from django.core.management.base import BaseCommand

OK = "OK  "
BAD = "FAIL"


class Command(BaseCommand):
    help = "Diagnose the Telegram configuration (token, network, webhook)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--timeout",
            type=int,
            default=10,
            help="Per-request timeout in seconds (default: 10).",
        )

    def handle(self, *args: object, **options: object) -> None:
        """Run every check and print a report.

        Raises:
            CommandError: If no Telegram bot token is configured.
        """
        timeout = int(options["timeout"])
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        api_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")

        failures = 0

        from apps.core.permissions import platform_enabled

        if not platform_enabled("telegram"):
            self.stdout.write(self.style.WARNING(f"{BAD}  TELEGRAM_ENABLED is off"))
            failures += 1
        else:
            self.stdout.write(f"{OK}  TELEGRAM_ENABLED is on")

        if not token:
            self.stdout.write(
                self.style.ERROR(f"{BAD}  TELEGRAM_BOT_TOKEN is empty — get one from @BotFather")
            )
            raise SystemExit(1)
        self.stdout.write(f"{OK}  TELEGRAM_BOT_TOKEN is set")

        # DNS + TCP first: a blocked network is the most common cause.
        host = api_base.split("://", 1)[-1].split("/", 1)[0]
        try:
            socket.create_connection((host, 443), timeout=timeout).close()
            self.stdout.write(f"{OK}  tcp: {host}:443 reachable")
        except OSError as exc:
            self.stdout.write(
                self.style.ERROR(
                    f"{BAD}  tcp: cannot reach {host}:443 ({exc}).\n"
                    "      Outbound HTTPS to Telegram is blocked or down.\n"
                    "      Check the firewall, or run the bot on a host that can\n"
                    "      reach api.telegram.org (a proxy/VPN is often required)."
                )
            )
            failures += 1
            self._summary(failures)
            raise SystemExit(1) from exc

        # TCP can be open while TLS is reset by a middlebox — a very different
        # problem, and the usual cause of "everything works except Telegram".
        try:
            import ssl

            ctx = ssl.create_default_context()
            with socket.create_connection((host, 443), timeout=timeout) as sock:
                with ctx.wrap_socket(sock, server_hostname=host) as tls:
                    tls.version()
            self.stdout.write(f"{OK}  tls: handshake with {host} succeeded")
        except ssl.SSLError as exc:
            self.stdout.write(
                self.style.ERROR(
                    f"{BAD}  tls: handshake with {host} failed ({exc}).\n"
                    "      TCP connects but TLS is reset — outbound HTTPS to\n"
                    "      Telegram is being interfered with on this host.\n"
                    "      The bot cannot send anything until this is resolved:\n"
                    "        • route the host's traffic through a working proxy, or\n"
                    "        • move the bot to a host that can reach Telegram."
                )
            )
            failures += 1
            self._summary(failures)
            raise SystemExit(1) from exc

        try:
            me = requests.get(f"{api_base}/bot{token}/getMe", timeout=timeout).json()
        except requests.RequestException as exc:
            self.stdout.write(self.style.ERROR(f"{BAD}  getMe failed: {exc}"))
            failures += 1
            self._summary(failures)
            raise SystemExit(1) from exc

        if not me.get("ok"):
            self.stdout.write(
                self.style.ERROR(
                    f"{BAD}  token rejected: {me.get('description')}\n"
                    "      The token is wrong or was revoked by @BotFather."
                )
            )
            raise SystemExit(1)
        bot = me["result"]
        self.stdout.write(f"{OK}  token valid — @{bot.get('username', '?')} (id {bot.get('id')})")

        try:
            info = (
                requests.get(f"{api_base}/bot{token}/getWebhookInfo", timeout=timeout)
                .json()
                .get("result", {})
            )
        except requests.RequestException as exc:
            self.stdout.write(self.style.ERROR(f"{BAD}  getWebhookInfo failed: {exc}"))
            failures += 1
            self._summary(failures)
            return

        if info.get("url"):
            self.stdout.write(f"{OK}  webhook: {info['url']}")
            if info.get("last_error_message"):
                self.stdout.write(
                    self.style.WARNING(f"      last error: {info['last_error_message']}")
                )
                failures += 1
        else:
            self.stdout.write(
                self.style.WARNING(
                    f"{BAD}  no webhook registered — run:\n"
                    "      python manage.py register_telegram_webhook https://<your-domain>"
                )
            )
            failures += 1

        pending = info.get("pending_update_count", 0)
        if pending:
            self.stdout.write(
                self.style.WARNING(
                    f"      {pending} update(s) pending — if the bot is not answering, "
                    "the public URL is probably unreachable."
                )
            )

        admin = os.getenv("TELEGRAM_ADMIN_USER_ID", "").strip()
        if admin:
            self.stdout.write(f"{OK}  TELEGRAM_ADMIN_USER_ID = {admin}")
        else:
            self.stdout.write(
                self.style.WARNING(f"{BAD}  TELEGRAM_ADMIN_USER_ID is empty — no admin")
            )
            failures += 1

        self._summary(failures)

    def _summary(self, failures: int) -> None:
        """Print the closing line.

        Args:
            failures: Number of failed checks.
        """
        if failures:
            self.stdout.write(
                self.style.ERROR(f"\n{failures} problem(s) found — see the hints above.")
            )
        else:
            self.stdout.write(self.style.SUCCESS("\nAll Telegram checks passed."))

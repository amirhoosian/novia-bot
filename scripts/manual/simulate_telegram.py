#!/usr/bin/env python3
"""Live Telegram webhook simulation — no real network calls.

Drives the real URLconf with a stubbed connector so every command can be
exercised locally. The automated equivalent lives in
``tests/test_telegram_webhook.py``.

    python scripts/manual/simulate_telegram.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
os.environ["DB_ENGINE"] = "django.db.backends.sqlite3"
os.environ["DB_NAME"] = ":memory:"
os.environ["TELEGRAM_BOT_TOKEN"] = "123:SIM"
os.environ["TELEGRAM_API_BASE"] = "https://api.telegram.org"
os.environ["ACTIVE_PLATFORM"] = "telegram"
os.environ.pop("AI_API_KEY", None)

import django  # noqa: E402

django.setup()

from django.core.management import call_command  # noqa: E402
from django.test import Client  # noqa: E402
from django.test.runner import DiscoverRunner  # noqa: E402
from django.test.utils import (  # noqa: E402
    setup_test_environment,
    teardown_test_environment,
)
from django.urls import resolve  # noqa: E402

ADMIN = "1008962574"


class Out:
    """Connector stub that records instead of calling Telegram."""

    def __init__(self) -> None:
        self.msg: list[str] = []
        self.kb: list[dict] = []
        self.edits: list[str] = []

    def send_message(self, c, t):
        self.msg.append(t)
        return {"message_id": 1}

    def send_message_with_id(self, c, t):
        self.msg.append(t)
        return "1"

    def send_message_with_markup(self, c, t, m):
        self.msg.append(t)
        self.kb.append(m)
        return {"message_id": 1}

    send_with_markup = send_message_with_markup

    def send_message_with_keyboard(self, c, t, k):
        self.msg.append(t)
        return {"message_id": 1}

    def send_inline_keyboard(self, c, t, b):
        self.msg.append(t)
        return {"message_id": 1}

    def edit_message_text(self, c, m, t, markup=None):
        self.edits.append(t)
        return {"message_id": m}

    def answer_callback_query(self, c, t=""):
        return {"ok": True}

    def send_photo(self, c, d, cap=""):
        return {"message_id": 1}


def main() -> int:
    """Run the simulation and print a table.

    Returns:
        ``0`` when every command answered with HTTP 200.
    """
    setup_test_environment()
    runner = DiscoverRunner(verbosity=0, interactive=False)
    cfg = runner.setup_databases()
    call_command("migrate", run_syncdb=True, verbosity=0)
    call_command("seed_plans", verbosity=0)

    from apps.bridge import commands as bc

    out = Out()

    def send(text: str, uid: str = ADMIN):
        """POST one command to the Telegram webhook."""
        out.msg.clear()
        out.kb.clear()
        bc._COMMAND_HANDLERS.clear()
        with patch("apps.platforms.registry.get_connector", return_value=out), patch(
            "apps.platforms.telegram.TelegramConnector", return_value=out
        ), patch("apps.platforms.bale.BaleConnector", return_value=out):
            response = Client().post(
                "/api/v1/bridge/webhooks/telegram/",
                data=json.dumps(
                    {
                        "update_id": 1,
                        "message": {
                            "message_id": 1,
                            "from": {"id": int(uid), "first_name": "amir"},
                            "chat": {"id": int(uid), "type": "private"},
                            "date": 1700000000,
                            "text": text,
                        },
                    }
                ),
                content_type="application/json",
            )
        return response, (out.msg[0] if out.msg else "")

    cases = [
        "/start", "/help", "/about", "/status", "/reset", "/ask سلام",
        "/subscribe pro", "/plans", "/my_subscription", "/wallet", "/history",
        "/extract", "/ocr", "/wordcount یک دو سه", "/upper hello", "/files",
        "/admin", "/admin_payments", "/my_payments", "/nonsense",
    ]

    print("=" * 68)
    print("TELEGRAM WEBHOOK SIMULATION (real URLconf, network stubbed)")
    print("=" * 68)
    passed = 0
    for command in cases:
        response, reply = send(command)
        first = reply.splitlines()[0] if reply else "(no reply)"
        status = "OK" if response.status_code == 200 else "FAIL"
        passed += 1 if response.status_code == 200 else 0
        print(f"{status:4} /{command[1:]:<20} {first[:42]}")

    print("-" * 68)
    print(f"{passed}/{len(cases)} commands returned HTTP 200")

    bc._COMMAND_HANDLERS.clear()
    with patch("apps.platforms.registry.get_connector", return_value=out):
        bale = Client().post(
            "/api/v1/bridge/webhooks/bale/",
            data=json.dumps({"message": {"text": "/start", "chat": {"id": 1}, "from": {"id": 1}}}),
            content_type="application/json",
        )
    print("Bale webhook     :", bale.status_code, bale.json())
    print("Mini App route   :", resolve("/api/v1/bridge/mini/").view_name)

    runner.teardown_databases(cfg)
    teardown_test_environment()
    print("SIMULATION COMPLETE")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Local webhook simulation — exercises the full stack without Bale.

Starts a stub of the Bale Bot API, points the connector at it, boots the
Django webhook through the real URLconf, and drives every command.

    python scripts/manual/simulate_webhook.py

This is a manual smoke tool; the automated equivalent lives in
``tests/test_webhook_integration.py``.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
os.environ["DB_ENGINE"] = "django.db.backends.sqlite3"
os.environ["DB_NAME"] = ":memory:"
os.environ["BALE_BOT_TOKEN"] = "SIMULATED-TOKEN"
os.environ["BALE_PROVIDER_TOKEN"] = "SIMULATED-PROVIDER-TOKEN"
os.environ["BALE_WEBHOOK_SECRET"] = ""
os.environ["AI_API_KEY"] = ""  # AI must degrade gracefully

SENT: list[dict] = []


class BaleStub(BaseHTTPRequestHandler):
    """Minimal stand-in for the Bale Bot API."""

    def _reply(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        """Record the call and answer like Bale does."""
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode() if length else "{}"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}
        SENT.append({"method": self.path.rsplit("/", 1)[-1], "payload": data})
        self._reply({"ok": True, "result": {"message_id": len(SENT)}})

    def do_GET(self) -> None:  # noqa: N802
        self._reply({"ok": True, "result": {"id": "tx", "status": "paid"}})

    def log_message(self, *args) -> None:
        """Silence the default stderr logging."""


def start_stub() -> HTTPServer:
    """Start the stub server on a free port and return it."""
    server = HTTPServer(("127.0.0.1", 0), BaleStub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    """Run the simulation and print a table of results."""
    import django

    django.setup()
    stub = start_stub()
    port = stub.server_address[1]
    os.environ["BALE_API_BASE"] = f"http://127.0.0.1:{port}"

    from django.test.utils import setup_test_environment, teardown_test_environment
    from django.test.runner import DiscoverRunner

    setup_test_environment()
    runner = DiscoverRunner(verbosity=0, interactive=False)
    old_config = runner.setup_databases()

    from django.test import Client
    from django.core.management import call_command

    call_command("migrate", run_syncdb=True, verbosity=0)
    call_command("seed_plans", verbosity=0)

    client = Client()
    url = "/api/v1/bridge/webhooks/bale/"

    def send(text: str, user: int = 900):
        """POST one text update and return (status, reply text)."""
        SENT.clear()
        response = client.post(
            url,
            data=json.dumps(
                {
                    "message": {
                        "text": text,
                        "chat": {"id": user},
                        "from": {"id": user},
                    }
                }
            ),
            content_type="application/json",
        )
        replies = [
            s["payload"].get("text", "")
            for s in SENT
            if s["method"] == "sendMessage"
        ]
        return response.status_code, (replies[0] if replies else "")

    cases = [
        "/start",
        "/help",
        "/about",
        "/status",
        "/reset",
        "/ask سلام چطوری",
        "/summarize متن نمونه",
        "/translate en سلام",
        "/subscribe pro",
        "/subscribe free",
        "/plans",
        "/my_subscription",
        "/cancel_subscription",
        "/wallet",
        "/history",
        "/files",
        "/extract",
        "/wordcount یک دو سه",
        "/convert pdf",
        "/ocr",
        "/merge",
        "/split 1",
        "/compress",
        "/upper hello",
        "/lower HELLO",
        "/trim a    b",
        "/count X aXbXc",
        "/dedupe x\nx",
        "/admin",
        "/admin_user_info 900",
        "/admin_discount welcome 20",
        "/admin_plan_create sem نیم‌سال 200000 180",
        "/unknown",
    ]

    print(f"{'COMMAND':<28} {'HTTP':<6} REPLY (first line)")
    print("-" * 92)
    failures = 0
    for command in cases:
        status, reply = send(command)
        first = (reply or "—").splitlines()[0] if reply else "—"
        ok = status == 200 and reply
        failures += 0 if ok else 1
        print(f"{command:<28} {status:<6} {first[:52]}")

    runner.teardown_databases(old_config)
    teardown_test_environment()
    stub.shutdown()

    print("-" * 92)
    print(f"{len(cases)} commands — {len(cases) - failures} replied, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

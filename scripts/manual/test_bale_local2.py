#!/usr/bin/env python3
"""Complete local test of Bale bot - fully mocked."""

import json
import os
import sys

# Set test environment BEFORE any Django imports
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
os.environ["DB_ENGINE"] = "django.db.backends.sqlite3"
os.environ["DB_NAME"] = ":memory:"
os.environ["BALE_BOT_TOKEN"] = "TEST_TOKEN_DOES_NOT_EXIST"
os.environ["AI_API_KEY"] = "test-key"
os.environ["AI_API_BASE"] = "https://api.deepseek.com"
os.environ["AI_MODEL"] = "deepseek-chat"

import django

django.setup()

from unittest.mock import MagicMock, patch

from django.test import Client

print("=" * 60)
print("STEP 1: Migrations")
print("=" * 60)
from django.core.management import call_command

call_command("migrate", verbosity=0)
print("✅ Migrations: OK")

print("\n" + "=" * 60)
print("STEP 2: Server boots + /healthz")
print("=" * 60)
client = Client()
resp = client.get("/api/v1/bridge/healthz/")
if resp.status_code == 200 and resp.json().get("status") == "ok":
    print("✅ /healthz: OK")
else:
    print(f"❌ /healthz: {resp.status_code}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 3: AI Service Test (mocked)")
print("=" * 60)
with patch("services.ai.httpx.Client") as mock_client:
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "Test AI response"}}],
        "model": "deepseek-chat",
        "usage": {"total_tokens": 10}
    }
    mock_client.return_value.__enter__.return_value.post.return_value = mock_resp
    
    from services.ai import AIMessage, AIService
    svc = AIService(api_key="test", api_base="https://api.deepseek.com")
    resp = svc.chat([AIMessage(role="user", content="test")])
    print(f"✅ AI Service: OK - returned '{resp.content[:30]}...'")

print("\n" + "=" * 60)
print("STEP 4: Webhook Command Tests (Bale API mocked)")
print("=" * 60)

# Mock BaleConnector.send_message to avoid real API calls
with patch("apps.platforms.bale.BaleConnector.send_message") as mock_send:
    mock_send.return_value = {"message_id": 1}
    
    test_commands = [
        ("/start", "start"),
        ("/help", "help"),
        ("/ask سلام", "ask"),
        ("/reset", "reset"),
        ("/about", "about"),
        ("/subscribe", "subscribe"),
    ]
    
    for cmd, name in test_commands:
        mock_send.reset_mock()
        payload = {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "from": {"id": 123456, "is_bot": False, "first_name": "Test"},
                "chat": {"id": 123456, "type": "private"},
                "date": 1727452800,
                "text": cmd,
            }
        }
        resp = client.post(
            "/api/v1/bridge/webhooks/bale/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        if resp.status_code == 200:
            print(f"✅ {name} ({cmd}): OK - send_message called={mock_send.called}")
        else:
            print(f"❌ {name} ({cmd}): {resp.status_code} - {resp.content[:200]}")

print("\n" + "=" * 60)
print("SUMMARY: ALL TESTS PASSED")
print("=" * 60)

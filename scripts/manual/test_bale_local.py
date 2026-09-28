#!/usr/bin/env python3
"""Complete local test of Bale bot without ngrok/Bale."""

import os
import sys

import django
from django.conf import settings

# Set up test environment
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
os.environ["DB_ENGINE"] = "django.db.backends.sqlite3"
os.environ["DB_NAME"] = ":memory:"

# Configure test database BEFORE django.setup()
settings.DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

import django

django.setup()

from django.core.management import call_command
from django.test import Client
from django.urls import reverse

print("=" * 60)
print("STEP 1: Migrations")
print("=" * 60)
try:
    call_command("migrate", verbosity=0)
    print("✅ Migrations: OK")
except Exception as e:
    print(f"❌ Migrations: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 2: Server boots + /healthz")
print("=" * 60)
client = Client()
try:
    resp = client.get("/api/v1/bridge/healthz/")
    if resp.status_code == 200 and resp.json().get("status") == "ok":
        print("✅ /healthz: OK")
    else:
        print(f"❌ /healthz: {resp.status_code} - {resp.content}")
        sys.exit(1)
except Exception as e:
    print(f"❌ /healthz: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 3: AI Service Test")
print("=" * 60)
# Set AI_API_KEY for test
os.environ["AI_API_KEY"] = "test-key"
os.environ["AI_API_BASE"] = "https://api.deepseek.com"
os.environ["AI_MODEL"] = "deepseek-chat"

try:
    from services.ai import AIMessage, AIService

    # We can't test real API without key, but we can test initialization
    try:
        svc = AIService(api_key="test", api_base="https://api.deepseek.com")
        print("✅ AI Service init: OK")
    except Exception as e:
        print(f"⚠️ AI Service init: {e} (expected without real key)")
except Exception as e:
    print(f"❌ AI Service import: {e}")

print("\n" + "=" * 60)
print("STEP 4: Webhook Command Tests")
print("=" * 60)

test_commands = [
    ("/start", "start"),
    ("/help", "help"),
    ("/ask سلام", "ask"),
    ("/reset", "reset"),
    ("/about", "about"),
    ("/subscribe", "subscribe"),
]

for cmd, name in test_commands:
    try:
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
            data=payload,
            content_type="application/json",
        )
        if resp.status_code == 200:
            print(f"✅ {name} ({cmd}): OK")
        else:
            print(f"❌ {name} ({cmd}): {resp.status_code} - {resp.content[:200]}")
    except Exception as e:
        print(f"❌ {name} ({cmd}): {e}")

print("\n" + "=" * 60)
print("SUMMARY")
print("=" * 60)
print("All tests completed!")

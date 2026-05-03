#!/usr/bin/env python
"""
Bale Bot Integration Setup and Testing Script

This script helps you:
1. Understand how the bot integration works
2. Test all components
3. Setup webhooks for each platform
"""

import os
import sys
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
BALE_BOT_TOKEN = os.getenv("BALE_BOT_TOKEN", "")
RUBIKA_BOT_TOKEN = os.getenv("RUBIKA_BOT_TOKEN", "")

COLORS = {
    "HEADER": "\033[95m",
    "BLUE": "\033[94m",
    "CYAN": "\033[96m",
    "GREEN": "\033[92m",
    "YELLOW": "\033[93m",
    "RED": "\033[91m",
    "END": "\033[0m",
    "BOLD": "\033[1m",
}


def print_header(text):
    print(f"\n{COLORS['BOLD']}{COLORS['HEADER']}{'='*70}{COLORS['END']}")
    print(f"{COLORS['BOLD']}{COLORS['HEADER']}  {text}{COLORS['END']}")
    print(f"{COLORS['BOLD']}{COLORS['HEADER']}{'='*70}{COLORS['END']}\n")


def print_section(text):
    print(f"{COLORS['CYAN']}{COLORS['BOLD']}{text}{COLORS['END']}")


def print_success(text):
    print(f"{COLORS['GREEN']}✓{COLORS['END']} {text}")


def print_warning(text):
    print(f"{COLORS['YELLOW']}⚠{COLORS['END']} {text}")


def print_error(text):
    print(f"{COLORS['RED']}✗{COLORS['END']} {text}")


def print_info(text):
    print(f"{COLORS['BLUE']}ℹ{COLORS['END']} {text}")


def explain_how_it_works():
    """Explain the complete flow of the bot integration"""
    print_header("HOW THE BOT INTEGRATION WORKS")
    
    print_section("1️⃣  SYSTEM ARCHITECTURE")
    print("""
    ┌─────────────────────────────────────────────────────────────┐
    │                    Bot Integration Backend                   │
    │              (Django REST API + Celery + MySQL)              │
    └─────────────────────────────────────────────────────────────┘
           ↑                    ↑                    ↑
           │                    │                    │
      TELEGRAM               BALE                 RUBIKA
      Webhook  ←────────────  Webhook  ←────────────  Webhook
      
    When user sends message on Telegram/Bale/Rubika:
    → Platform sends webhook to your server
    → Server processes message
    → Celery creates async file transfer task
    → File is downloaded and re-uploaded to target platform
    """)
    
    print_section("2️⃣  CURRENT SETUP STATUS")
    
    checks = [
        ("Telegram Token", TELEGRAM_BOT_TOKEN),
        ("Bale Token", BALE_BOT_TOKEN),
        ("Rubika Token", RUBIKA_BOT_TOKEN),
    ]
    
    for name, token in checks:
        if token:
            truncated = token[:20] + "..." if len(token) > 20 else token
            print_success(f"{name}: {truncated}")
        else:
            print_error(f"{name}: NOT SET")
    
    print_section("3️⃣  WEBHOOK ENDPOINTS AVAILABLE")
    print("""
    • Telegram: POST http://your-domain/api/v1/bridge/webhooks/telegram/
    • Bale:     POST http://your-domain/api/v1/bridge/webhooks/bale/
    • Rubika:   POST http://your-domain/api/v1/bridge/webhooks/rubika/
    
    These endpoints are ALREADY set up in Django!
    """)
    
    print_section("4️⃣  WHY NOTHING HAPPENS WHEN YOU START")
    print("""
    ❌ PROBLEM 1: Webhook not configured on platform
       → Bale/Telegram/Rubika don't know where to send messages
       → Messages go to platform server, not your server
    
    ❌ PROBLEM 2: Django server not running
       → Server must be running to receive webhooks
    
    ❌ PROBLEM 3: Celery worker not running
       → File transfer tasks are queued but not processed
    
    ❌ PROBLEM 4: No /start command handler
       → Bot doesn't respond to /start
    """)
    
    print_section("5️⃣  COMPLETE STARTUP SEQUENCE")
    print("""
    Step 1: Start Django Server
    ─────────────────────────────
    $ python manage.py runserver
    Server runs on http://127.0.0.1:8000
    
    Step 2: Start Redis
    ─────────────────────────────
    $ redis-server
    Celery broker runs on redis://127.0.0.1:6379/0
    
    Step 3: Start Celery Worker
    ─────────────────────────────
    $ celery -A config worker -l info
    Processes file transfer tasks
    
    Step 4: Configure Webhooks on Each Platform
    ─────────────────────────────────────────────
    
    For Bale:
      - Go to @botfather on Bale
      - Use /setwebhook command
      - Set URL: https://your-domain.com/api/v1/bridge/webhooks/bale/
    
    For Telegram:
      - Call API: https://api.telegram.org/botTOKEN/setWebhook
      - With parameter: url=https://your-domain.com/api/v1/bridge/webhooks/telegram/
    
    For Rubika:
      - Call API: https://botapi.rubika.ir/v3/TOKEN/updateBotEndpoints
      - Set endpoint URL
    
    Step 5: Test the Bot
    ─────────────────────────────
    - Send a message to your bot
    - Should receive webhook on server
    - File transfer task created
    - Celery processes transfer
    """)


def explain_database_schema():
    """Explain the database structure"""
    print_header("DATABASE SCHEMA")
    
    print_section("📊 USERS TABLE (accounts_user)")
    print("""
    ┌──────────────────────────────────────┐
    │ User Account                         │
    ├──────────────────────────────────────┤
    │ id: Primary Key                      │
    │ email: Unique                        │
    │ phone_number: Unique (optional)      │
    │ password: Hashed                     │
    │ is_active: Boolean                   │
    │ date_joined: DateTime                │
    └──────────────────────────────────────┘
    """)
    
    print_section("🔗 LINKED IDENTITIES TABLE (accounts_external_identity)")
    print("""
    ┌──────────────────────────────────────┐
    │ Platform Identity Linking            │
    ├──────────────────────────────────────┤
    │ id: Primary Key                      │
    │ user_id: Foreign Key → User          │
    │ platform: "telegram"/"bale"/"rubika" │
    │ external_user_id: Platform UID       │
    │ external_username: Optional          │
    │ linked_at: DateTime                  │
    └──────────────────────────────────────┘
    
    Example:
    - User (id=5) is linked to:
      - Telegram user 12345
      - Bale user 67890
      - Rubika user 11111
    """)
    
    print_section("💾 FILE TRANSFER TABLE (bridge_bridge_transfer)")
    print("""
    ┌──────────────────────────────────────┐
    │ File Transfer Record                 │
    ├──────────────────────────────────────┤
    │ id: Primary Key                      │
    │ user_id: Foreign Key → User          │
    │ source_platform: "telegram"...       │
    │ target_platform: "bale"...           │
    │ source_file_ref: Platform file ID    │
    │ target_chat_ref: Destination chat    │
    │ status: pending/success/failed       │
    │ created_at: Timestamp                │
    │ completed_at: Finish time            │
    │ error_message: If failed             │
    └──────────────────────────────────────┘
    
    Example:
    - Transfer ID 1:
      - User: 5 (the user who sent file)
      - From: Telegram (file_id: abc123)
      - To: Bale (chat_id: xyz789)
      - Status: success
    """)


def explain_api_usage():
    """Explain how to use the API"""
    print_header("API USAGE GUIDE")
    
    print_section("1️⃣  REGISTER NEW USER")
    print("""
    POST /api/v1/accounts/register/
    
    Request:
    {
        "email": "user@example.com",
        "password": "securepass123",
        "password_confirm": "securepass123"
    }
    
    Response:
    {
        "user": {
            "id": 5,
            "email": "user@example.com",
            "is_active": true
        },
        "refresh": "eyJ...",
        "access": "eyJ..."
    }
    """)
    
    print_section("2️⃣  LOGIN")
    print("""
    POST /api/v1/accounts/login/
    
    Request:
    {
        "login": "user@example.com",
        "password": "securepass123"
    }
    
    Response:
    {
        "refresh": "eyJ...",
        "access": "eyJ..."
    }
    """)
    
    print_section("3️⃣  CREATE LINK TOKEN")
    print("""
    POST /api/v1/accounts/link-tokens/create/
    Headers: Authorization: Bearer {access_token}
    
    Request:
    {
        "ttl_seconds": 600  # Optional, default 10 min
    }
    
    Response:
    {
        "token": "abc123xyz789",
        "expires_at": "2026-04-26T12:30:00Z"
    }
    """)
    
    print_section("4️⃣  LINK PLATFORM IDENTITY")
    print("""
    POST /api/v1/accounts/link-tokens/redeem/
    
    Request (from Telegram bot):
    {
        "link_token": "abc123xyz789",
        "platform": "telegram",
        "external_user_id": "12345",
        "external_username": "john_doe"
    }
    
    Response:
    {
        "identity": {
            "platform": "telegram",
            "external_user_id": "12345",
            "external_username": "john_doe"
        }
    }
    """)
    
    print_section("5️⃣  RELAY FILE BETWEEN PLATFORMS")
    print("""
    POST /api/v1/bridge/relay-file/
    Headers: Authorization: Bearer {access_token}
    
    Request:
    {
        "source_platform": "telegram",
        "target_platform": "bale",
        "source_file_ref": "AgAC8_xyz...",
        "target_chat_ref": "12345",
        "caption": "Document",
        "idempotency_key": "tx-001"  # Optional but recommended
    }
    
    Response (202 Accepted):
    {
        "id": 1,
        "status": "pending",
        "queued": true
    }
    """)


def explain_webhook_flow():
    """Explain the webhook flow"""
    print_header("WEBHOOK FLOW EXPLAINED")
    
    print("""
    📱 USER SENDS MESSAGE ON BALE
    │
    ├─ User types: "Hello" and sends message
    ├─ Message includes file attachment
    ├─ Bale receives message
    │
    ├─ Bale checks if bot has webhook configured
    ├─ If yes: sends webhook POST to your server
    ├─ If no: message not delivered to bot
    │
    ↓
    🖥️  YOUR SERVER RECEIVES WEBHOOK
    │
    ├─ POST /api/v1/bridge/webhooks/bale/
    ├─ Body: {
    │    "update": {
    │        "type": "NewMessage",
    │        "chat_id": "user123",
    │        "new_message": {
    │            "message_id": "msg456",
    │            "text": "Hello",
    │            "sender_id": "bale_user_id",
    │            "file": {"file_id": "file789"}
    │        }
    │    }
    │  }
    │
    ├─ Server looks up: is this user linked in our system?
    ├─ If no: return 404 (user not linked)
    ├─ If yes: create BridgeTransfer record
    │
    ↓
    ⚙️  CELERY WORKER PROCESSES TASK
    │
    ├─ Task: Download file from source platform
    ├─ Task: Upload file to target platform
    ├─ Task: Update transfer status
    ├─ Task: Store result in database
    │
    ↓
    ✅ COMPLETE
    """)


def system_requirements():
    """Show system requirements"""
    print_header("SYSTEM REQUIREMENTS & SETUP")
    
    print_section("✅ REQUIRED SERVICES")
    
    services = [
        ("Python 3.9+", "Language runtime"),
        ("Django 5.1", "Web framework"),
        ("MySQL/MariaDB", "Database"),
        ("Redis", "Message broker for Celery"),
        ("Celery 5.4", "Async task queue"),
    ]
    
    for service, desc in services:
        print_success(f"{service:20} - {desc}")
    
    print_section("📦 TERMINAL WINDOWS NEEDED")
    print("""
    Window 1: Django Server
    $ python manage.py runserver
    Runs on http://127.0.0.1:8000
    
    Window 2: Celery Worker
    $ celery -A config worker -l info
    Processes async tasks
    
    Window 3: Redis (if not system service)
    $ redis-server
    Message broker
    
    Window 4: Monitoring (optional)
    $ celery -A config events
    Real-time task monitoring
    """)
    
    print_section("🔑 ENVIRONMENT VARIABLES")
    print("""
    REQUIRED:
    ✓ TELEGRAM_BOT_TOKEN
    ✓ BALE_BOT_TOKEN
    ✓ BALE_API_BASE
    ✓ RUBIKA_BOT_TOKEN
    ✓ RUBIKA_API_BASE
    ✓ MYSQL_DATABASE, MYSQL_USER, MYSQL_PASSWORD
    ✓ CELERY_BROKER_URL
    ✓ DJANGO_SECRET_KEY
    
    OPTIONAL:
    ○ TELEGRAM_WEBHOOK_SECRET
    ○ BALE_WEBHOOK_SECRET
    ○ RUBIKA_WEBHOOK_SECRET
    """)


def main():
    """Main menu"""
    print_header("BOT INTEGRATION GUIDE & TROUBLESHOOTING")
    
    print_section("📚 SELECT TOPIC:")
    print("""
    1. How the bot integration works (Architecture)
    2. Database schema explanation
    3. API usage examples
    4. Webhook flow explained
    5. System requirements & setup
    6. Exit
    """)
    
    while True:
        choice = input(f"\n{COLORS['BOLD']}Select option (1-6): {COLORS['END']}").strip()
        
        if choice == "1":
            explain_how_it_works()
        elif choice == "2":
            explain_database_schema()
        elif choice == "3":
            explain_api_usage()
        elif choice == "4":
            explain_webhook_flow()
        elif choice == "5":
            system_requirements()
        elif choice == "6":
            print(f"\n{COLORS['GREEN']}Goodbye!{COLORS['END']}\n")
            sys.exit(0)
        else:
            print_error("Invalid option. Try again.")


if __name__ == "__main__":
    main()

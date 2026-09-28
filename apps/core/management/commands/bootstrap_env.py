"""Management command to bootstrap environment variables.

Auto-generates DJANGO_SECRET_KEY and BALE_WEBHOOK_SECRET if not present.
Never overwrites existing values in .env file.
"""

import secrets
from pathlib import Path

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Bootstrap environment variables (.env) with auto-generated secrets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--env-file",
            type=str,
            default=".env",
            help="Path to .env file (default: .env)",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite existing values (use with caution)",
        )

    def handle(self, *args, **options):
        env_file = Path(options["env_file"])
        force = options["force"]

        # Read existing .env if exists
        env_vars = {}
        if env_file.exists():
            with open(env_file, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, value = line.split("=", 1)
                        env_vars[key.strip()] = value.strip()

        # Auto-generate DJANGO_SECRET_KEY if missing
        if "DJANGO_SECRET_KEY" not in env_vars or force:
            env_vars["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(50)
            self.stdout.write(self.style.SUCCESS("Generated DJANGO_SECRET_KEY"))
        else:
            self.stdout.write("DJANGO_SECRET_KEY already exists, skipping")

        # Auto-generate BALE_WEBHOOK_SECRET if missing
        if "BALE_WEBHOOK_SECRET" not in env_vars or force:
            env_vars["BALE_WEBHOOK_SECRET"] = secrets.token_urlsafe(32)
            self.stdout.write(self.style.SUCCESS("Generated BALE_WEBHOOK_SECRET"))
        else:
            self.stdout.write("BALE_WEBHOOK_SECRET already exists, skipping")

        # Ensure DJANGO_DEBUG is set for dev
        if "DJANGO_DEBUG" not in env_vars:
            env_vars["DJANGO_DEBUG"] = "True"
            self.stdout.write("Set DJANGO_DEBUG=True")

        # Ensure DJANGO_ALLOWED_HOSTS is set
        if "DJANGO_ALLOWED_HOSTS" not in env_vars:
            env_vars["DJANGO_ALLOWED_HOSTS"] = "*"
            self.stdout.write("Set DJANGO_ALLOWED_HOSTS=*")

        # Ensure DB_ENGINE defaults to sqlite for local dev
        if "DB_ENGINE" not in env_vars:
            env_vars["DB_ENGINE"] = "django.db.backends.sqlite3"
            env_vars["DB_NAME"] = "db.sqlite3"
            self.stdout.write("Set DB_ENGINE=sqlite3 (file db.sqlite3)")

        # Main admin numeric id — documented default, never a secret.
        if "BALE_ADMIN_USER_ID" not in env_vars:
            env_vars["BALE_ADMIN_USER_ID"] = "259162804"
            self.stdout.write("Set BALE_ADMIN_USER_ID=259162804 (main admin)")

        # Non-secret defaults so the bot boots with a predictable configuration.
        defaults = {
            "DJANGO_ALLOWED_HOSTS": "*",
            "AI_PROVIDER": "deepseek",
            "AI_API_BASE": "https://api.deepseek.com",
            "AI_MODEL": "deepseek-chat",
            "PAYMENT_CURRENCY": "IRR",
            "PAYMENT_SANDBOX": "true",
            "SUBSCRIPTION_ENABLED": "true",
            "BALE_API_BASE": "https://tapi.bale.ai/",
        }
        for key, value in defaults.items():
            if key not in env_vars:
                env_vars[key] = value

        # Keys that stay empty until the operator fills them in.
        for key in ("BALE_BOT_TOKEN", "BALE_PROVIDER_TOKEN", "AI_API_KEY"):
            env_vars.setdefault(key, "")

        # Write back to .env
        with open(env_file, "w", encoding="utf-8") as f:
            for key, value in sorted(env_vars.items()):
                f.write(f"{key}={value}\n")

        self.stdout.write(self.style.SUCCESS(f"\nEnvironment bootstrapped: {env_file.absolute()}"))
        self.stdout.write("Add your BALE_BOT_TOKEN, BALE_PROVIDER_TOKEN, and AI_API_KEY to .env")

"""Create the main admin record for a platform (idempotent).

    python manage.py create_admin --platform telegram
    python manage.py create_admin --platform telegram --user-id 1008962574
"""

from __future__ import annotations

import os

from django.core.management.base import BaseCommand

from apps.core.permissions import default_platform
from apps.adminpanel.services import AdminService


class Command(BaseCommand):
    help = "Create the main admin record for a platform (idempotent)."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--user-id",
            type=str,
            default="",
            help="Numeric user id (defaults to <PLATFORM>_ADMIN_USER_ID).",
        )
        parser.add_argument(
            "--platform",
            type=str,
            default="",
            help="Platform name (defaults to ACTIVE_PLATFORM).",
        )

    def handle(self, *args: object, **options: object) -> None:
        """Create or update the main admin record.

        Raises:
            CommandError: If the resulting id is empty.
        """
        platform = str(options["platform"] or default_platform()).strip().lower()
        user_id = str(options["user_id"] or "").strip()
        if user_id:
            os.environ[f"{platform.upper()}_ADMIN_USER_ID"] = user_id
        if not user_id and not os.getenv(f"{platform.upper()}_ADMIN_USER_ID", "").strip():
            from django.core.management.base import CommandError

            raise CommandError(
                f"No admin id for '{platform}'. Pass --user-id or set "
                f"{platform.upper()}_ADMIN_USER_ID."
            )
        admin = AdminService.ensure_main_admin(platform=platform)
        self.stdout.write(
            self.style.SUCCESS(f"Main admin ready: {admin.platform}:{admin.user_id}")
        )

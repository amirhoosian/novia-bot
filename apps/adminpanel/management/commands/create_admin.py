"""Create the main admin record (idempotent)."""

from django.core.management.base import BaseCommand

from apps.adminpanel.services import AdminService


class Command(BaseCommand):
    help = "Create the main admin record from BALE_ADMIN_USER_ID (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--user-id",
            type=str,
            default="",
            help="Numeric Bale id (defaults to BALE_ADMIN_USER_ID).",
        )
        parser.add_argument("--platform", type=str, default="bale")

    def handle(self, *args, **options):
        if options["user_id"]:
            import os

            os.environ["BALE_ADMIN_USER_ID"] = options["user_id"]
        admin = AdminService.ensure_main_admin(platform=options["platform"])
        self.stdout.write(self.style.SUCCESS(f"Main admin ready: {admin.platform}:{admin.user_id}"))

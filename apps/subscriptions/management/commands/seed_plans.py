"""Seed the three default subscription plans (idempotent)."""

from django.core.management.base import BaseCommand

from apps.subscriptions.services import SubscriptionService


class Command(BaseCommand):
    help = "Create the default plans (رایگان / حرفه‌ای / ویژه) if they are missing."

    def handle(self, *args, **options):
        created = SubscriptionService.seed_default_plans()
        self.stdout.write(self.style.SUCCESS(f"Plans seeded: {created} created, 0 overwritten."))

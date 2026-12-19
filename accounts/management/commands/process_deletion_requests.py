"""
Run daily (cron / systemd timer):  python manage.py process_deletion_requests
Executes account deletions whose grace period has ended (SRS ACCT-92).
"""
from django.core.management.base import BaseCommand

from accounts.privacy import process_due_requests


class Command(BaseCommand):
    help = "Execute account deletion requests whose grace period ended."

    def handle(self, *args, **options):
        stats = process_due_requests()
        self.stdout.write(self.style.SUCCESS(", ".join(f"{k}={v}" for k, v in sorted(stats.items())) or "nothing due"))
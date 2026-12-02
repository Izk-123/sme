"""
Retention for the audit log (SDD §6 "retention rules").

    python manage.py prune_audit_log              # AUDIT_RETENTION_DAYS (default 730 = 2 years)
    python manage.py prune_audit_log --days 365

Schedule weekly. This is the ONLY code path allowed to remove audit rows.
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from core.models import AuditLog


class Command(BaseCommand):
    help = "Delete audit entries older than N days."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=getattr(settings, "AUDIT_RETENTION_DAYS", 730))

    def handle(self, *args, days, **options):
        deleted, _ = AuditLog.objects.purge_older_than(days)
        self.stdout.write(self.style.SUCCESS(f"Removed {deleted} audit entries older than {days} days."))
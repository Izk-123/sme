"""
The daily billing job (SDD §5.10, §8.7). Schedule it once a day (cron/systemd):

    python manage.py run_billing_cycle

Does three things: advances every subscription's lifecycle, re-activates read-only
Free businesses that now fit their limits, and sends renewal reminders (once per
due date). Safe to run twice: reminders are keyed in ReminderLog, and a cache
lock stops two copies running together. Replaces `sweep_subscriptions`.
"""
import logging

from django.core.cache import cache
from django.core.management.base import BaseCommand

from subscriptions.models import Subscription
from subscriptions.services import reactivate_if_within_limits, send_renewal_reminder

logger = logging.getLogger(__name__)
LOCK_KEY = "lock:run_billing_cycle"


class Command(BaseCommand):
    help = "Advance subscription states and send renewal reminders."

    def handle(self, *args, **options):
        if not cache.add(LOCK_KEY, "1", timeout=30 * 60):
            self.stdout.write("Another billing run is in progress; exiting.")
            return
        try:
            moved = reactivated = reminded = failed = 0
            subs = Subscription.objects.select_related("plan", "organization")
            for sub in subs.iterator():
                try:
                    moved += int(sub.refresh_status())
                    reactivated += int(reactivate_if_within_limits(sub.organization))
                    reminded += int(send_renewal_reminder(sub))
                except Exception:
                    failed += 1
                    logger.exception("Billing cycle failed for subscription %s", sub.pk)
            self.stdout.write(self.style.SUCCESS(
                f"state changes: {moved}, reactivated: {reactivated}, "
                f"reminders sent: {reminded}, failures: {failed}"
            ))
        finally:
            cache.delete(LOCK_KEY)
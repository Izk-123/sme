"""
NOT-03: the daily summary to the owner.

    python manage.py send_daily_summary                 # today (local time)
    python manage.py send_daily_summary --dry-run       # print, send nothing
    python manage.py send_daily_summary --org 3 --date 2026-11-27

Schedule once each evening (cron / systemd timer), e.g. 18:00 Africa/Blantyre.

Rules (SDD §5.11):
  * Recipients are users whose role holds the summary.receive permission.
  * Respects each user's settings. In-app always works; EMAIL only on paid plans.
  * Skips cancelled businesses and businesses with no activity in the last week.
  * Idempotent: DailySummaryLog is unique per (business, user, day), and a cache
    lock stops two copies running together.
  * A failure for one owner is logged and never stops the others.
WhatsApp joins this job once templates are approved and the message wallet
(SUB-09) exists.
"""
import logging
from collections import Counter
from datetime import date

from django.core.cache import cache
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from django.utils import timezone

from accounts.models import Membership
from core.models import DailySummaryLog, NotificationSetting
from core.notifications import notify_user
from core.permissions import Perm, roles_with
from core.summaries import build_daily_summary, had_recent_activity
from subscriptions.models import SubscriptionStatus

logger = logging.getLogger(__name__)
LOCK_KEY = "lock:send_daily_summary"


class Command(BaseCommand):
    help = "Send the end-of-day summary to business owners."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="YYYY-MM-DD (default: today, local time)")
        parser.add_argument("--org", type=int, help="Only this organization id.")
        parser.add_argument("--dry-run", action="store_true", help="Print the messages; send and record nothing.")

    def handle(self, *args, date=None, org=None, dry_run=False, **options):
        try:
            day = date and __import__("datetime").date.fromisoformat(date) or timezone.localdate()
        except ValueError:
            raise CommandError("--date must look like 2026-11-27")

        if not dry_run and not cache.add(LOCK_KEY, "1", timeout=30 * 60):
            self.stdout.write("Another summary run is in progress; exiting.")
            return
        try:
            stats = self._run(day, org, dry_run)
        finally:
            if not dry_run:
                cache.delete(LOCK_KEY)

        self.stdout.write(self.style.SUCCESS(
            f"{day}: " + ", ".join(f"{k}={v}" for k, v in sorted(stats.items())) or "nothing to do"
        ))

    # ------------------------------------------------------------------

    def _run(self, day: date, org_id, dry_run):
        stats = Counter()
        built = {}   # one summary per business, shared by all its owners

        recipients = (
            Membership.objects
            .filter(role__slug__in=roles_with(Perm.SUMMARY_RECEIVE), is_active=True)
            .select_related("user", "organization", "organization__subscription__plan")
            .order_by("organization_id")
        )
        if org_id:
            recipients = recipients.filter(organization_id=org_id)

        for membership in recipients.iterator():
            try:
                outcome = self._handle(membership, day, built, dry_run)
            except Exception:
                logger.exception("Daily summary failed for membership %s", membership.pk)
                outcome = "failed"
            stats[outcome] += 1
        return stats

    def _handle(self, membership, day, built, dry_run):
        org, user = membership.organization, membership.user
        sub = getattr(org, "subscription", None)

        if sub is None or sub.status == SubscriptionStatus.CANCELLED:
            return "skipped_inactive_account"

        settings_ = NotificationSetting.lookup(user, org)
        if not settings_.daily_summary:
            return "skipped_opted_out"

        if org.pk not in built:
            built[org.pk] = build_daily_summary(org, day) if had_recent_activity(org, day) else None
        summary = built[org.pk]
        if summary is None:
            return "skipped_no_activity"

        if dry_run:
            self.stdout.write(f"\n--- to {user.email or user.get_username()} ---\n{summary.body}\n")
            return "dry_run"

        # Claim the day first. A second run (or a second process) finds the row and stops.
        log, created = DailySummaryLog.objects.get_or_create(
            organization=org, recipient=user, summary_date=day,
        )
        if not created:
            return "skipped_already_sent"

        channels = []
        if settings_.summary_in_app:
            notify_user(user, summary.title, summary.short, level="info", url=reverse("home"))
            channels.append("app")

        # Email is a paid-plan channel (SDD §5.11: the Free plan gets in-app notices only).
        if settings_.summary_email and user.email and not sub.plan.is_free:
            try:
                send_mail(summary.subject, summary.body, None, [user.email], fail_silently=False)
                channels.append("email")
            except Exception:
                logger.exception("Daily summary email failed for user %s", user.pk)

        if not channels:
            log.delete()     # nothing was delivered: let the next run try again
            return "skipped_no_channel"

        log.channels = ",".join(channels)
        log.save(update_fields=["channels"])
        return "sent"
"""
Sale notifications for owners (SRS ENG-09).

  * One in-app Notification per active owner, via notify_user()
    (row + live push over the WebSocket).
  * After commit only: a rolled-back sale sends nothing.
  * Skips the person who recorded the sale and owners who switched
    "sale alerts" off in accounts.NotificationPreference.
  * No network calls here. Paid channels (WhatsApp, SMS) live in the
    daily-summary job and the planned "messaging" app.
  * Wrapped in try/except: a notification bug must never break a sale.

Notification preferences live in accounts.NotificationPreference, which
is per-user, per-business. "Muted for this org" therefore means: this
user has a membership in `org_id` AND their NotificationPreference row
has sale_alerts=False. The `user__memberships__organization_id` join
enforces the org scope without needing a `NotificationPreference.
organization` FK.
"""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.urls import NoReverseMatch, reverse

from sales.models import Sale

from .notifications import notify_user

logger = logging.getLogger(__name__)


def _sale_list_url() -> str:
    try:
        return reverse("sale_list")
    except NoReverseMatch:
        return "/"


def _notify_owners(sale_id: int, org_id: int, creator_id: int | None) -> None:
    """
    Post-commit fan-out. Re-fetches the sale instead of holding a stale
    instance — the signal fires before the transaction commits, so the
    row we were handed could be rolled back between dispatch and here.
    """
    try:
        sale = Sale.objects.filter(pk=sale_id).first()
        if sale is None or (sale.total or 0) <= 0:
            return

        # Local import avoids a circular import at module load:
        # accounts models pull in Membership → Role → … at import time.
        from accounts.models import Membership, NotificationPreference

        # Owners who muted sale alerts for THIS business. Scoped via the
        # user's memberships so a user in two businesses can mute one and
        # still receive alerts for the other.
        muted = set(
            NotificationPreference.objects
            .filter(user__memberships__organization_id=org_id, sale_alerts=False)
            .values_list("user_id", flat=True)
        )
        owners = (
            Membership.objects
            .filter(organization_id=org_id, role__slug="owner", is_active=True)
            .exclude(user_id=creator_id)
            .select_related("user")
        )

        url, message = _sale_list_url(), f"Sale #{sale.pk}: MK{sale.total:,.0f}"
        for membership in owners:
            if membership.user_id in muted:
                continue
            notify_user(
                membership.user,
                "New sale recorded",
                message,
                level="success",
                url=url,
            )
    except Exception:
        logger.exception("Sale notification failed for sale %s", sale_id)


@receiver(post_save, sender=Sale)
def notify_sale_created(sender, instance: Sale, created: bool, **kwargs) -> None:
    if not created or not getattr(instance, "organization_id", None):
        return
    sale_id, org_id = instance.pk, instance.organization_id
    creator_id = getattr(instance, "created_by_id", None)
    transaction.on_commit(lambda: _notify_owners(sale_id, org_id, creator_id))
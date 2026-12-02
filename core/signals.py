"""
Sale notifications for owners.

  * One in-app Notification per active owner, via notify_user() (row + live push).
  * After commit only: a rolled-back sale sends nothing.
  * Skips the person who recorded the sale and owners who switched
    "sale alerts" off (ENG-09).
  * No network calls here. Paid channels live in the daily summary job.
  * Wrapped in try/except: a notification bug must never break a sale.
"""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.urls import NoReverseMatch, reverse

from sales.models import Sale

from .models import NotificationSetting
from .notifications import notify_user

logger = logging.getLogger(__name__)


def _sale_list_url() -> str:
    try:
        return reverse("sale_list")
    except NoReverseMatch:
        return "/"


def _notify_owners(sale_id: int, org_id: int, creator_id: int | None) -> None:
    """Post-commit fan-out. Re-fetches the sale instead of holding a stale instance."""
    try:
        sale = Sale.objects.filter(pk=sale_id).first()
        if sale is None or (sale.total or 0) <= 0:
            return

        # Local import avoids a circular import at module load.
        from accounts.models import Membership

        muted = set(
            NotificationSetting.objects
            .filter(organization_id=org_id, sale_alerts=False)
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
            notify_user(membership.user, "New sale recorded", message, level="success", url=url)
    except Exception:
        logger.exception("Sale notification failed for sale %s", sale_id)


@receiver(post_save, sender=Sale)
def notify_sale_created(sender, instance: Sale, created: bool, **kwargs) -> None:
    if not created or not getattr(instance, "organization_id", None):
        return
    sale_id, org_id = instance.pk, instance.organization_id
    creator_id = getattr(instance, "created_by_id", None)
    transaction.on_commit(lambda: _notify_owners(sale_id, org_id, creator_id))
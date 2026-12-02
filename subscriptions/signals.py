"""
  * New Organization -> FREE subscription (SUB-03).
  * First Sale -> start the one-time Business taste (SUB-04), after the sale
    commits and never able to break the sale.
"""
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from organizations.models import Organization

from . import conf
from .services import start_initial_subscription, start_taste

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Organization)
def create_initial_subscription(sender, instance, created, **kwargs):
    if created:
        start_initial_subscription(instance)


@receiver(post_save, sender="sales.Sale")
def start_taste_on_first_sale(sender, instance, created, **kwargs):
    if not created or conf.taste_trigger() != "first_sale":
        return
    org_id = instance.organization_id

    def _start():
        try:
            start_taste(org_id)
        except Exception:
            logger.exception("Could not start taste for organization %s", org_id)

    transaction.on_commit(_start)
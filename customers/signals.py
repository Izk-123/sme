"""
Safety-net signals: keep the cached balance and allocations correct when
data changes OUTSIDE the normal views (admin edits, shell, future imports).

Rules (same as the suppliers app):
  * A failure here is logged, never raised. Django runs post_save inside
    the triggering transaction; crashing would roll back the user's action
    for a bookkeeping problem. refresh_customer() uses a savepoint, so a
    swallowed database error cannot poison the outer transaction.
  * When a Sale moves from one customer to another, BOTH are refreshed.
    This is the hook that voids/returns (SAL-04) will rely on.
"""
import logging

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import Customer, Payment
from .services import refresh_customer

logger = logging.getLogger(__name__)


def _refresh(customer_id):
    """Refresh one customer. Never raises."""
    if not customer_id:
        return
    try:
        refresh_customer(customer_id)
    except Customer.DoesNotExist:
        return  # customer is gone; nothing to refresh
    except Exception:
        logger.exception("Failed to refresh customer %s", customer_id)


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------

@receiver([post_save, post_delete], sender=Payment)
def on_payment_change(sender, instance, **kwargs):
    # PaymentCreateView refreshes explicitly (loudly) and sets this flag so
    # the work is not done twice.
    if getattr(instance, "_skip_signal_refresh", False):
        return
    _refresh(instance.customer_id)


# ---------------------------------------------------------------------------
# Sales (lazy string sender: customers must not import sales at load time)
# ---------------------------------------------------------------------------

@receiver(pre_save, sender="sales.Sale")
def capture_old_sale_customer(sender, instance, **kwargs):
    if not instance.pk:
        return
    instance._old_customer_id = (
        sender.objects.filter(pk=instance.pk)
        .values_list("customer_id", flat=True)
        .first()
    )


@receiver([post_save, post_delete], sender="sales.Sale")
def on_sale_change(sender, instance, **kwargs):
    # Cash sales with no customer (the high-volume case) exit here.
    _refresh(instance.customer_id)
    _refresh(getattr(instance, "_old_customer_id", None))
"""
One checkout attempt against a subscription plan (SRS SUB-02, SDD §5.5).

Lifecycle: pending -> (verified with the gateway) -> success + applied, or failed.
`applied` is the idempotency guard: the callback and the webhook can both fire,
and PayChangu retries webhooks, but a payment extends the subscription once.
"""
import uuid

from django.db import models

from subscriptions.models import Subscription, SubscriptionPlan


def generate_tx_ref():
    """Unique reference sent to PayChangu and echoed back. Module-level for migrations."""
    return str(uuid.uuid4())


class PaymentTransaction(models.Model):
    STATUS_CHOICES = [("pending", "Pending"), ("success", "Success"), ("failed", "Failed")]

    tx_ref = models.CharField(max_length=64, unique=True, default=generate_tx_ref)

    # PROTECT: payment history must survive anything done to the subscription.
    subscription = models.ForeignKey(
        Subscription, on_delete=models.PROTECT, related_name="payment_transactions",
    )
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT, related_name="+")

    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text="Expected amount in WHOLE kwacha. Verified against the gateway.",
    )
    currency = models.CharField(max_length=10, default="MWK")
    billing_period = models.CharField(max_length=10, default="monthly")
    first_month_offer = models.BooleanField(
        default=False, help_text="True if this price included the first-month offer (SUB-05).",
    )

    provider = models.CharField(max_length=20, default="paychangu")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    applied = models.BooleanField(default=False)

    raw_verification = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.tx_ref} ({self.status})"
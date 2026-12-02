"""
Plans, subscriptions, invoices (SRS SUB-01 to SUB-08, SDD §5.6).

The Organization subscribes, not the User. `0` in any max_* field means
unlimited.

Lifecycle (SDD §5.6):
  FREE (ACTIVE on the free plan) -> first sale starts the TASTE (TRIALING,
  once per business) -> pays: ACTIVE on a paid plan -> period ends: GRACE ->
  grace ends: RESTRICTED (read-only, nothing deleted).
  A taste that ends unpaid returns to FREE if usage fits, else RESTRICTED.

The transition rules live in services.refresh_subscription(); this file
only holds data and small derived properties.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.utils import timezone

from organizations.models import Organization

from . import conf

UNLIMITED = 0

# Back-compat names for older imports. Real values come from settings.
GRACE_PERIOD_DAYS = conf.grace_days()
DEFAULT_TRIAL_DAYS = conf.taste_days()
DEFAULT_TRIAL_PLAN_SLUG = conf.taste_plan_slug()

WHOLE_KWACHA = Decimal("1")


class SubscriptionPlan(models.Model):
    """A tier. `features` is a flat {slug: bool} map: add flags there, not as fields."""

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)
    price_monthly = models.DecimalField(max_digits=12, decimal_places=2)
    price_annual = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional fixed yearly price. Overrides the yearly discount.",
    )
    quarterly_discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("5.00"),
        help_text="Discount for paying 3 months up front (SUB-06).",
    )
    yearly_discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("16.67"),
        help_text="Discount for paying 12 months. 16.67 = pay 10 months, get 12.",
    )
    max_users = models.PositiveIntegerField(default=1, help_text="0 = unlimited")
    max_products = models.PositiveIntegerField(default=10, help_text="0 = unlimited")
    max_branches = models.PositiveIntegerField(default=1, help_text="0 = unlimited")
    max_transactions_month = models.PositiveIntegerField(default=50, help_text="0 = unlimited")
    features = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "price_monthly"]

    def __str__(self):
        return self.name

    @property
    def is_free(self):
        return self.price_monthly <= 0

    def has_feature(self, feature_name):
        return bool(self.features.get(feature_name, False))

    def get_limit(self, field_name):
        """None when unlimited, so callers can write `if limit is not None and ...`."""
        value = getattr(self, field_name)
        return None if value == UNLIMITED else value

    def price_for(self, period):
        """List price for a billing period, in whole kwacha (PayChangu takes whole numbers)."""
        if period == "monthly":
            raw = self.price_monthly
        elif period == "yearly" and self.price_annual:
            raw = self.price_annual
        elif period in ("quarterly", "yearly"):
            months, pct = (
                (3, self.quarterly_discount_percent) if period == "quarterly"
                else (12, self.yearly_discount_percent)
            )
            raw = self.price_monthly * months * (Decimal(100) - pct) / Decimal(100)
        else:
            raise ValueError(f"Unknown billing period: {period!r}")
        return raw.quantize(WHOLE_KWACHA, rounding=ROUND_HALF_UP)


class SubscriptionStatus(models.TextChoices):
    TRIALING = "trialing", "Business taste"
    ACTIVE = "active", "Active"
    GRACE = "grace", "Grace period"
    RESTRICTED = "restricted", "Restricted"
    CANCELLED = "cancelled", "Cancelled"


class Subscription(models.Model):
    """One per Organization. Use services.get_subscription(org) rather than org.subscription."""

    BILLING_PERIODS = [(k, v) for k, v in conf.PERIOD_LABELS.items()]

    organization = models.OneToOneField(
        Organization, on_delete=models.CASCADE, related_name="subscription",
    )
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(
        max_length=20, choices=SubscriptionStatus.choices, default=SubscriptionStatus.ACTIVE,
    )
    billing_period = models.CharField(max_length=10, choices=BILLING_PERIODS, default="monthly")

    # trial_end is the end of the Business TASTE (name kept to avoid a rename migration).
    trial_end = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    grace_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)

    # One-time flags, enforced on the server (SUB-04, SUB-05).
    taste_used = models.BooleanField(default=False)
    first_month_offer_used = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.organization.name} - {self.plan.name} ({self.status})"

    def refresh_status(self, save=True):
        """Advance the lifecycle if a date has passed. `save` kept for old callers."""
        from .services import refresh_subscription
        return refresh_subscription(self)

    @property
    def can_write(self):
        """False = read-only mode: nothing is deleted, only new records are blocked."""
        return self.status not in (SubscriptionStatus.RESTRICTED, SubscriptionStatus.CANCELLED)

    @property
    def is_trialing(self):
        return self.status == SubscriptionStatus.TRIALING

    @property
    def days_remaining_in_trial(self):
        if not self.is_trialing or not self.trial_end:
            return 0
        return max((self.trial_end - timezone.now()).days, 0)

    @property
    def days_until_renewal(self):
        if not self.current_period_end or self.plan.is_free:
            return None
        return (self.current_period_end - timezone.now()).days

    def has_feature(self, feature_name):
        return self.plan.has_feature(feature_name)


class Invoice(models.Model):
    """A billing record for one paid period."""

    STATUS_CHOICES = [("pending", "Pending"), ("paid", "Paid"), ("failed", "Failed")]

    # PROTECT: money records are history and must not vanish with a cascade.
    subscription = models.ForeignKey(Subscription, on_delete=models.PROTECT, related_name="invoices")
    invoice_number = models.CharField(max_length=50, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    period_start = models.DateField()
    period_end = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Invoice {self.invoice_number} - {self.amount}"


class Payment(models.Model):
    """A payment applied to an invoice (gateway-verified or entered manually)."""

    METHOD_CHOICES = [
        ("paychangu", "PayChangu"),
        ("airtel_money", "Airtel Money"),
        ("tnm_mpamba", "TNM Mpamba"),
        ("bank", "Bank"),
        ("card", "Card"),
        ("other", "Other"),
    ]

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(max_length=20, choices=METHOD_CHOICES)
    transaction_ref = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=20, default="success")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Second line of defence against applying one gateway payment twice.
            models.UniqueConstraint(
                fields=["transaction_ref"],
                condition=~models.Q(transaction_ref=""),
                name="uniq_subscription_payment_ref",
            ),
        ]

    def __str__(self):
        return f"Payment {self.amount} for {self.invoice}"


class ReminderLog(models.Model):
    """
    One row per (subscription, reminder kind, due date). The unique key is
    what makes the billing job safe to run twice (SUB-07, SDD §5.10).
    """

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="reminders")
    kind = models.CharField(max_length=4)          # d5, d2, d0
    due_date = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "kind", "due_date"], name="uniq_reminder_per_due_date",
            ),
        ]

    def __str__(self):
        return f"{self.subscription_id} {self.kind} for {self.due_date}"
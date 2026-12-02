"""
Customers, payments and payment allocations.

Balance model (SRS CRD-02, SDD §4.3)
------------------------------------
    balance = opening_balance
            + Σ (sale.total - sale.amount_paid)     unpaid part of each sale
            - Σ payment.amount                      every repayment

`outstanding_balance` is a CACHE of that formula. Only update_balance()
may write it. A negative value means the customer has credit with us.

Allocation model (SRS CRD-03)
-----------------------------
PaymentAllocation records which sale each repayment settled. It never
feeds the balance; it only feeds ageing and the customer statement.
The rows are rebuilt from scratch by customers.services.reallocate_customer(),
so they can always be repaired and can never drift.

History is never erased (SDD §4.4, CRD-04):
  * Payment.customer is PROTECT, so a customer with repayments cannot be
    deleted.
  * Customers are deactivated, never deleted (the admin blocks delete).
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import Lower

from organizations.models import Organization

ZERO = Decimal("0.00")


class Customer(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="customers",
    )
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=20, blank=True)
    location = models.CharField(max_length=200, blank=True)

    opening_balance = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="What this customer owed before they were added to ChumaFlow.",
    )
    # editable=False keeps it out of every ModelForm and makes the admin
    # show it read-only. Derived value: never assign it outside update_balance().
    outstanding_balance = models.DecimalField(
        max_digits=12, decimal_places=2, default=0, editable=False,
        help_text="Derived: opening balance + unpaid-from-sales - payments.",
    )

    is_active = models.BooleanField(
        default=True,
        help_text="Deactivate instead of deleting, so history keeps its link.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["organization", "is_active"], name="cust_org_active_idx"),
        ]
        constraints = [
            # Case-insensitive unique name per business. The form gives a
            # friendly message; this stops races and admin edits.
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_customer_name_per_org",
            ),
        ]

    def __str__(self):
        return self.name

    # ------------------------------------------------------------------
    # Balance
    # ------------------------------------------------------------------

    def calculate_balance(self):
        """Live balance from history. Read-only: does not save anything."""
        unpaid_from_sales = (
            self.sales.annotate(
                unpaid=ExpressionWrapper(
                    F("total") - F("amount_paid"),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ).aggregate(t=Sum("unpaid"))["t"]
            or ZERO
        )
        paid = self.payments.aggregate(t=Sum("amount"))["t"] or ZERO
        return self.opening_balance + unpaid_from_sales - paid

    def update_balance(self):
        """
        Recompute and store the cached balance. Idempotent.

        Locks the row so two concurrent payments cannot interleave. The
        write is skipped when nothing changed. Returns the new balance.
        """
        with transaction.atomic():
            locked = Customer.objects.select_for_update().get(pk=self.pk)
            new_balance = locked.calculate_balance()
            if locked.outstanding_balance != new_balance:
                locked.outstanding_balance = new_balance
                locked.save(update_fields=["outstanding_balance"])
            # Keep the caller's in-memory instance consistent.
            self.outstanding_balance = new_balance
        return new_balance


class Payment(models.Model):
    """A repayment received from a customer. Reduces what they owe."""

    PAYMENT_METHODS = [
        ("cash", "Cash"),
        ("airtel_money", "Airtel Money"),
        ("tnm_mpamba", "TNM Mpamba"),
        ("bank", "Bank Transfer"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="payments",
    )
    # PROTECT: repayments are ledger history. Deleting a customer must fail
    # loudly instead of silently erasing what they paid.
    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="payments",
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payment_method = models.CharField(
        max_length=20, choices=PAYMENT_METHODS, default="cash",
    )
    reference = models.CharField(
        max_length=100, blank=True,
        help_text="Optional reference, e.g. invoice or transaction ID.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True,
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # The cash report filters by organization and day.
            models.Index(fields=["organization", "-created_at"], name="cpay_org_created_idx"),
        ]

    def __str__(self):
        return f"{self.customer.name} - MK{self.amount} ({self.payment_method})"


class PaymentAllocation(models.Model):
    """
    Which sale a repayment settled. Rebuilt by services.reallocate_customer();
    never edit these rows by hand.
    """

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="payment_allocations",
    )
    payment = models.ForeignKey(
        Payment, on_delete=models.CASCADE, related_name="allocations",
    )
    sale = models.ForeignKey(
        "sales.Sale", on_delete=models.CASCADE, related_name="payment_allocations",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["payment", "sale"], name="uniq_payment_sale_allocation",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.payment_id} -> Sale #{self.sale_id}: MK{self.amount}"
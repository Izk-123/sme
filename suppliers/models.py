"""
Supplier and SupplierPayment models (SRS SUP-01, SUP-02).

Balance formula (SDD §4.3):

    outstanding = opening_balance
                + Σ deliveries        (each at the cost recorded on that delivery)
                + Σ unpaid expenses   (Expense.on_credit = True)
                - Σ payments

Invariants:
  1. A delivery's cost is frozen on StockMovement.unit_cost, so later
     average-cost changes never revalue an old delivery.
  2. Only on_credit expenses count; paying cash must not raise what you owe.
  3. opening_balance carries debt from before ChumaFlow.

`outstanding_balance` is a cache: calculate_balance() is the single
formula (read-only), update_balance() stores it. The signals keep it
fresh and the recompute_balances command repairs any drift.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import Coalesce, Lower

from organizations.models import Organization

ZERO = Decimal("0.00")


class Supplier(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="suppliers",
    )
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)

    # Cache. Write ONLY inside update_balance().
    outstanding_balance = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO, editable=False,
    )
    opening_balance = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO,
        help_text="What you already owed this supplier before using ChumaFlow.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text=(
            "Inactive suppliers are hidden from pickers and the default "
            "list, but their history and balance are preserved."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["organization", "is_active"]),
        ]
        constraints = [
            # Case-insensitive unique name per business (form gives the
            # friendly message; this stops races and admin edits).
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_supplier_name_per_org",
            ),
        ]

    def __str__(self):
        return self.name

    # ------------------------------------------------------------------
    # Balance
    # ------------------------------------------------------------------

    def calculate_balance(self):
        """
        The balance formula, computed live from history. Read-only.

        Must stay identical to the totals on the supplier detail page.
        """
        # Prefer the cost frozen on the delivery; old rows without one fall
        # back to the product's current cost.
        line_cost = Coalesce(
            F("unit_cost"),
            F("product__cost_price"),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        )
        purchase_total = (
            self.stock_movements.filter(movement_type="purchase")
            .aggregate(t=Sum(ExpressionWrapper(
                F("quantity") * line_cost,
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )))["t"]
            or ZERO
        )
        expense_total = (
            self.expenses.filter(on_credit=True).aggregate(t=Sum("amount"))["t"] or ZERO
        )
        payment_total = self.payments.aggregate(t=Sum("amount"))["t"] or ZERO

        return self.opening_balance + purchase_total + expense_total - payment_total

    def update_balance(self):
        """
        Recompute and store the cached balance. Idempotent.

        Row lock (real on PostgreSQL, no-op on SQLite) stops two
        simultaneous payments from interleaving. The write is skipped when
        nothing changed. Returns the new balance.
        """
        with transaction.atomic():
            locked = Supplier.objects.select_for_update().get(pk=self.pk)
            new_balance = locked.calculate_balance()
            if locked.outstanding_balance != new_balance:
                locked.outstanding_balance = new_balance
                locked.save(update_fields=["outstanding_balance", "updated_at"])
            self.outstanding_balance = new_balance
        return new_balance


class SupplierPayment(models.Model):
    """A payment made to a supplier. Reduces what we owe."""

    PAYMENT_METHODS = [
        ("cash", "Cash"),
        ("airtel_money", "Airtel Money"),
        ("tnm_mpamba", "TNM Mpamba"),
        ("bank", "Bank Transfer"),
        ("other", "Other"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="supplier_payments",
    )
    # PROTECT: payments are ledger history and must never vanish with a supplier.
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="payments",
    )
    date = models.DateField()
    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    method = models.CharField(max_length=20, choices=PAYMENT_METHODS, default="cash")
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True,
    )

    class Meta:
        ordering = ["-date", "-id"]
        indexes = [
            # The cash report filters by organization and date range.
            models.Index(fields=["organization", "date"], name="spay_org_date_idx"),
        ]

    def __str__(self):
        return f"{self.date} -> {self.supplier.name} MK{self.amount}"
"""
Expense and ExpenseCategory (SRS EXP-01, EXP-02, EXP-03).

Money rules
-----------
  * Every active expense reduces profit, paid or not (accrual).
  * Only on_credit=True expenses raise what you owe a supplier.
  * payment_method says how money LEFT the business (cash report). It is
    required when paid and must be empty when on credit.
  * Stock you resell is NOT an expense (Receive Stock handles it).

Void instead of delete (EXP-03)
-------------------------------
Expenses are never deleted. A void keeps the row with who, when and why.

  Expense.objects      -> active expenses only (the default)
  Expense.all_objects  -> everything, including voided

Because related managers use the default manager, supplier.expenses, the
profit report, the cash report and supplier balances all ignore voided
expenses automatically. Use all_objects only to LIST or EXPORT history.
Saving a void fires the supplier signals, so balances refresh by themselves.
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.db.models import Q
from django.db.models.functions import Lower

from organizations.models import Organization


class ExpenseCategory(models.Model):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="expense_categories",
    )
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Expense categories"
        constraints = [
            # Case-insensitive unique name per business (SDD §13 #9).
            models.UniqueConstraint(
                Lower("name"), "organization", name="uniq_expense_category_per_org",
            ),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def get_or_create_for(cls, organization, name):
        """
        Case-insensitive get-or-create that survives a race: if two requests
        create the same new category together, the loser fetches the winner's.
        """
        name = " ".join(name.split())
        found = cls.objects.filter(organization=organization, name__iexact=name).first()
        if found:
            return found
        try:
            with transaction.atomic():
                return cls.objects.create(organization=organization, name=name)
        except IntegrityError:
            return cls.objects.get(organization=organization, name__iexact=name)


class ActiveExpenseManager(models.Manager):
    """Default manager: hides voided expenses everywhere by default."""

    def get_queryset(self):
        return super().get_queryset().filter(is_void=False)


class Expense(models.Model):
    PAYMENT_METHODS = [
        ("cash", "Cash"),
        ("airtel_money", "Airtel Money"),
        ("tnm_mpamba", "TNM Mpamba"),
        ("bank", "Bank Transfer"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="expenses",
    )
    date = models.DateField()
    # PROTECT: a category in use cannot be deleted out from under its expenses.
    category = models.ForeignKey(
        ExpenseCategory, on_delete=models.PROTECT, null=True,
        related_name="expenses",
    )
    description = models.CharField(max_length=255, blank=True)
    amount = models.DecimalField(
        max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    # PROTECT: a supplier with expenses cannot be deleted (SDD §4.4).
    supplier = models.ForeignKey(
        "suppliers.Supplier", on_delete=models.PROTECT,
        null=True, blank=True, related_name="expenses",
        help_text="Optional. Link this expense to a supplier if it came from one.",
    )
    on_credit = models.BooleanField(
        default=False,
        help_text="Tick if you have NOT paid yet. Only unpaid expenses count as owed.",
    )
    payment_method = models.CharField(
        max_length=20, blank=True, choices=PAYMENT_METHODS,
        help_text="How it was paid. Required unless 'on credit' is ticked.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+",
    )

    # ---- Void (EXP-03) ----
    is_void = models.BooleanField(default=False, db_index=True)
    void_reason = models.CharField(max_length=255, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+",
    )

    # FIRST manager is the default: keep `objects` on top.
    objects = ActiveExpenseManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["-date", "-id"]
        indexes = [
            models.Index(fields=["organization", "date"], name="exp_org_date_idx"),
            models.Index(fields=["supplier", "on_credit"], name="exp_supplier_credit_idx"),
        ]
        constraints = [
            # A credit expense must name who is owed and have no payment method.
            models.CheckConstraint(
                condition=(
                    Q(on_credit=False)
                    | (Q(supplier__isnull=False) & Q(payment_method=""))
                ),
                name="expense_credit_needs_supplier_no_method",
            ),
        ]

    def __str__(self):
        return f"{self.date} - {self.category} - MK{self.amount}"

    def clean(self):
        """Business rules, enforced for the app AND the admin."""
        super().clean()
        if self.is_void:
            return  # never block voiding an old row that predates these rules

        if self.on_credit:
            if not self.supplier_id:
                raise ValidationError(
                    {"supplier": "Choose the supplier you still owe for this expense."}
                )
            self.payment_method = ""  # nothing has been paid yet
        elif not self.payment_method:
            raise ValidationError(
                {"payment_method": "Say how this was paid, or tick 'on credit'."}
            )

        if (
            self.supplier_id and self.organization_id
            and self.supplier.organization_id != self.organization_id
        ):
            raise ValidationError({"supplier": "That supplier belongs to another business."})
# organizations/models.py
"""
The business (tenant) every other record is scoped to.

A User belongs to an Organization through a Membership — see
accounts.models.Membership — not a foreign key on User. A single user
can own one business and be a cashier at another.

This model is the multi-tenancy root: every business record carries
an `organization` FK, and every queryset in every app is filtered by
it. Adding a new business record without an FK to Organization is a
cross-tenant data leak waiting to happen.
"""
import re

from django.db import models


class Organization(models.Model):
    BUSINESS_TYPES = [
        ("retail", "Retail / Shop"),
        ("wholesale", "Wholesale / Distribution"),
        ("manufacturing", "Manufacturing"),
        ("restaurant", "Restaurant / Food"),
        ("hospitality", "Hotel / Guesthouse"),
        ("salon", "Salon / Barbershop"),
        ("workshop", "Workshop / Repair"),
        ("services", "Professional Services"),
        ("education", "School / Training"),
        ("agriculture", "Agriculture / Agribusiness"),
        ("other", "Other"),
    ]

    SIZE_CHOICES = [
        ("micro", "Micro (1–5 employees)"),
        ("small", "Small (6–30 employees)"),
        ("medium", "Medium (31–100+ employees)"),
    ]

    # Currency codes the app knows how to render. Adding a new one
    # requires a matching entry in core/templatetags/money.py SYMBOLS.
    CURRENCY_CHOICES = [
        ("MWK", "Malawian Kwacha"),
        ("USD", "US Dollar"),
    ]

    # ------------------------------------------------------------------
    # Core identity
    # ------------------------------------------------------------------

    name = models.CharField(max_length=200)

    business_type = models.CharField(
        max_length=20,
        choices=BUSINESS_TYPES,
        default="retail",
        help_text=(
            "Set properly at onboarding step 1. The default exists so "
            "the Organization row can be created at signup time before "
            "the owner has answered the wizard's questions."
        ),
    )

    business_size = models.CharField(
        max_length=20,
        choices=SIZE_CHOICES,
        default="micro",
    )

    currency = models.CharField(
        max_length=10,
        choices=CURRENCY_CHOICES,
        default="MWK",
        help_text="ISO currency code. Used by every money display.",
    )

    # ------------------------------------------------------------------
    # Module selection (see note below on onboarding_completed)
    # ------------------------------------------------------------------

    enabled_modules = models.JSONField(default=list, blank=True)

    onboarding_completed = models.BooleanField(
        default=False,
        help_text=(
            "Set to True once the owner finishes the onboarding wizard. "
            "Distinct from enabled_modules, which records WHICH modules "
            "are on — a business that selects zero modules has still "
            "finished onboarding."
        ),
    )

    # ------------------------------------------------------------------
    # Location / contact
    # ------------------------------------------------------------------

    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, blank=True)
    phone_number = models.CharField(max_length=20, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Organization"
        verbose_name_plural = "Organizations"
        indexes = [
            # Admins filter by business_type; small table so cheap, but
            # the index cost is negligible.
            models.Index(fields=["business_type"], name="org_business_type_idx"),
        ]

    def __str__(self):
        return self.name

    # ------------------------------------------------------------------
    # Currency helpers
    # ------------------------------------------------------------------

    def save(self, *args, **kwargs):
        # Normalise the currency code to uppercase so a CSV import of
        # "mwk" doesn't create a second class of currency. The check
        # against CURRENCY_CHOICES happens at the form layer; this is
        # a defence for the admin and shell.
        if self.currency:
            self.currency = self.currency.strip().upper()
        super().save(*args, **kwargs)

    @property
    def currency_symbol(self):
        """Human-readable symbol used by templates and PDF exports."""
        from core.templatetags.money import SYMBOLS
        return SYMBOLS.get(self.currency, self.currency)

    # ------------------------------------------------------------------
    # Phone normalisation
    # ------------------------------------------------------------------

    def clean(self):
        """
        Normalise the phone number if one is set. Uses the same helper
        as SignupForm so the number format is consistent everywhere.
        """
        super().clean()
        if self.phone_number:
            try:
                from accounts.verification import normalize_malawi_phone
            except ImportError:
                # accounts is optional for a bare Organization fixture.
                return
            normalised = normalize_malawi_phone(self.phone_number)
            if normalised is not None:
                self.phone_number = normalised

    # ------------------------------------------------------------------
    # Cross-reference notes
    # ------------------------------------------------------------------
    #
    # `subscription` is the reverse accessor of
    # subscriptions.models.Subscription (related_name="subscription").
    # There is no forward OneToOneField here — that was removed on
    # purpose so a Subscription can be created independently of the
    # Organization row.
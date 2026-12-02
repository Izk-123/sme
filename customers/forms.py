"""
Forms for the customers app.

Neither form exposes `organization`: the view injects it, it is never
round-tripped through HTML. Both rely on BootstrapFormMixin for styling.
"""
from decimal import Decimal

from django import forms
from django.db.models import Q

from core.forms import BootstrapFormMixin

from .models import Customer, Payment


class CustomerForm(BootstrapFormMixin, forms.ModelForm):
    """
    Create OR edit a customer (CRD-01, CRD-04).

    `opening_balance` is the editable figure. `outstanding_balance` is
    derived and refreshed by the view after saving.
    """

    opening_balance = forms.DecimalField(
        max_digits=12, decimal_places=2,
        min_value=0, initial=0, required=False,
        help_text=(
            "Amount this customer already owed you before using ChumaFlow. "
            "Leave at 0 for a new customer."
        ),
    )

    class Meta:
        model = Customer
        fields = ["name", "phone", "location", "opening_balance"]

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Name is required.")

        # Same-business duplicate check, case-insensitive. Includes inactive
        # customers: reactivate the old record instead of making a twin.
        qs = Customer.objects.filter(organization=self.organization, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(
                "You already have a customer with this name. "
                "Add the town or a number to tell them apart."
            )
        return name

    def clean_opening_balance(self):
        # An empty box arrives as None; the column is NOT NULL.
        return self.cleaned_data.get("opening_balance") or Decimal("0")


class PaymentForm(BootstrapFormMixin, forms.ModelForm):
    """
    Record a repayment received from a customer.

    The customer list is limited to this business. It shows active
    customers PLUS any customer who still owes money, so deactivating a
    debtor can never make it impossible to collect from them.
    """

    amount = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
    )

    class Meta:
        model = Payment
        fields = ["customer", "amount", "payment_method", "reference"]

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        if self.organization is not None:
            self.fields["customer"].queryset = (
                Customer.objects
                .filter(organization=self.organization)
                .filter(Q(is_active=True) | Q(outstanding_balance__gt=0))
                .order_by("name")
            )
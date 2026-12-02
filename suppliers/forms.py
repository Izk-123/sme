"""
Supplier and SupplierPayment forms.

Both are scoped to an organization passed by the view; without it the
supplier dropdown would leak other businesses' suppliers.
"""
from datetime import timedelta

from django import forms
from django.db.models import Q
from django.utils import timezone

from .models import Supplier, SupplierPayment

# A typo such as "2020" would silently move cash into another month's report.
MAX_PAYMENT_AGE = timedelta(days=365)


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "phone", "email", "address", "opening_balance", "is_active"]
        widgets = {
            "name":            forms.TextInput(attrs={"class": "form-control"}),
            "phone":           forms.TextInput(attrs={"class": "form-control"}),
            "email":           forms.EmailInput(attrs={"class": "form-control"}),
            "address":         forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "opening_balance": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "is_active":       forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        # New suppliers always start active. On edit the checkbox lets the
        # owner deactivate/reactivate without deleting history.
        if not self.instance.pk:
            del self.fields["is_active"]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Name is required.")

        qs = Supplier.objects.filter(organization=self.organization, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("You already have a supplier with this name.")
        return name


class SupplierPaymentForm(forms.ModelForm):
    class Meta:
        model = SupplierPayment
        fields = ["supplier", "date", "amount", "method", "reference", "notes"]
        widgets = {
            "supplier":  forms.Select(attrs={"class": "form-select"}),
            "date":      forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "amount":    forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0.01"}),
            "method":    forms.Select(attrs={"class": "form-select"}),
            "reference": forms.TextInput(attrs={"class": "form-control"}),
            "notes":     forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        self.fields["date"].initial = timezone.localdate

        if self.organization:
            # Active suppliers PLUS any inactive one we still owe (or that
            # holds our credit), so deactivating never blocks settling up.
            self.fields["supplier"].queryset = (
                Supplier.objects
                .filter(organization=self.organization)
                .filter(Q(is_active=True) | ~Q(outstanding_balance=0))
                .order_by("name")
            )

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount is None or amount <= 0:
            raise forms.ValidationError("Payment amount must be greater than zero.")
        return amount

    def clean_date(self):
        day = self.cleaned_data["date"]
        today = timezone.localdate()
        if day > today:
            raise forms.ValidationError("Payment date can't be in the future.")
        if day < today - MAX_PAYMENT_AGE:
            raise forms.ValidationError(
                "That date is more than a year ago. Check the year. Debts from "
                "before ChumaFlow belong in the supplier's opening balance."
            )
        return day
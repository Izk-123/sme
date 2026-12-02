"""
Expense forms.

ExpenseForm
  * `category_name` is free text (existing name or a new one), not a
    ModelChoiceField. It is deliberately NOT called `category`: a
    ModelForm would assign the text straight onto instance.category.
  * Credit/paid rules live on Expense.clean(); this form only clears the
    payment method when on credit.
  * Supplier list: active suppliers, plus the expense's current supplier
    when editing, so a closed account is not reopened by new debt.

ExpenseVoidForm
  * Collects the reason and marks the expense void (EXP-03).
"""
from datetime import timedelta

from django import forms
from django.utils import timezone

from suppliers.models import Supplier

from .models import Expense, ExpenseCategory

# Names people type for "stock I resell" (EXP-02). The whitespace-collapsed,
# lower-cased name is compared, so "Stock  Purchase" is caught too.
BLOCKED_CATEGORY_NAMES = {
    "purchases", "purchase", "stock", "stock purchase",
    "inventory", "goods", "goods for resale",
}

# A typo such as "2020" would silently move money into another month's report.
MAX_EXPENSE_AGE = timedelta(days=366)


class ExpenseForm(forms.ModelForm):
    category_name = forms.CharField(
        label="Category", max_length=100,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "list": "expense-category-options",
            "autocomplete": "off",
            "placeholder": "e.g. Packaging, Rent, Transport…",
        }),
        help_text="Pick an existing category or type a new name to create one.",
    )

    class Meta:
        model = Expense
        fields = ["date", "description", "amount", "supplier", "on_credit", "payment_method"]
        widgets = {
            "date":           forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "description":    forms.TextInput(attrs={"class": "form-control"}),
            "amount":         forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "supplier":       forms.Select(attrs={"class": "form-select"}),
            "on_credit":      forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "payment_method": forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        # Declared fields append at the end; restore the template's order.
        self.order_fields([
            "date", "category_name", "description", "amount",
            "supplier", "on_credit", "payment_method",
        ])

        self.fields["date"].initial = timezone.localdate

        self.category_names = []  # feeds the <datalist>
        if self.organization:
            self.category_names = list(
                self.organization.expense_categories
                .order_by("name").values_list("name", flat=True)
            )
            suppliers = Supplier.objects.filter(organization=self.organization)
            active = suppliers.filter(is_active=True)
            if self.instance.pk and self.instance.supplier_id:
                active = suppliers.filter(is_active=True) | suppliers.filter(
                    pk=self.instance.supplier_id
                )
            self.fields["supplier"].queryset = active.order_by("name")

        self.fields["supplier"].required = False
        self.fields["supplier"].empty_label = "— None (rent, salaries, utilities…) —"

        # Editing: prefill the category text.
        if self.instance.pk and self.instance.category_id:
            self.fields["category_name"].initial = self.instance.category.name

    def clean_category_name(self):
        name = " ".join(self.cleaned_data["category_name"].split())
        if not name:
            raise forms.ValidationError("Category is required.")
        if name.lower() in BLOCKED_CATEGORY_NAMES:
            raise forms.ValidationError(
                "Stock you buy to resell is not an expense. "
                "Record it under Receive Stock instead."
            )
        return name

    def clean_date(self):
        day = self.cleaned_data["date"]
        today = timezone.localdate()
        if day > today:
            raise forms.ValidationError("The date can't be in the future.")
        if day < today - MAX_EXPENSE_AGE:
            raise forms.ValidationError(
                "That date is more than a year ago. Check the year."
            )
        return day

    def clean(self):
        data = super().clean()
        # Nothing was paid on credit, so the cash report must not see a method.
        # (Expense.clean() enforces the rest of the credit/paid rules.)
        if data.get("on_credit"):
            data["payment_method"] = ""
        return data

    def save(self, commit=True):
        expense = super().save(commit=False)
        org = self.organization or expense.organization
        name = self.cleaned_data.get("category_name")
        if org and name:
            expense.category = ExpenseCategory.get_or_create_for(org, name)
        if commit:
            expense.save()
        return expense


class ExpenseVoidForm(forms.ModelForm):
    """Void an expense with a required reason (EXP-03)."""

    class Meta:
        model = Expense
        fields = ["void_reason"]
        labels = {"void_reason": "Why are you voiding this expense?"}
        widgets = {"void_reason": forms.TextInput(attrs={"class": "form-control"})}

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["void_reason"].required = True

    def clean_void_reason(self):
        return " ".join(self.cleaned_data["void_reason"].split())

    def clean(self):
        data = super().clean()
        # Set BEFORE the model's own validation runs, so Expense.clean()
        # skips its rules and an old row can always be voided.
        self.instance.is_void = True
        self.instance.voided_at = timezone.now()
        self.instance.voided_by = self.user
        return data
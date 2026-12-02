"""
Product, stock-receive, adjustment, and import forms.

Existing forms (ProductForm, ReceiveStockForm) unchanged from the last
delivery. New forms in this version:

  * StockAdjustmentForm — backs PRD-03. Encodes action (increase /
    decrease), reason, and free-text notes.

  * ProductImportForm — backs PRD-07. Validates file type and size
    before the CSV is even parsed. Parsing errors surface in the
    view, not here, because they need row numbers.
"""
from decimal import Decimal

from django import forms

from suppliers.models import Supplier

from .models import Product, StockMovement


class ProductForm(forms.ModelForm):
    """Product create/edit. Cost price is required so profit isn't a guess."""

    class Meta:
        model = Product
        fields = [
            "name", "sku", "category", "price", "cost_price",
            "stock_quantity", "low_stock_threshold", "barcode",
            "unit", "product_type",
        ]
        widgets = {
            "name":               forms.TextInput(attrs={"class": "form-control"}),
            "sku":                forms.TextInput(attrs={"class": "form-control"}),
            "category":           forms.TextInput(attrs={"class": "form-control"}),
            "price":              forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "cost_price":         forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
            "stock_quantity":     forms.NumberInput(attrs={"class": "form-control", "min": 0}),
            "low_stock_threshold": forms.NumberInput(attrs={"class": "form-control", "min": 0}),
            "barcode":            forms.TextInput(attrs={"class": "form-control"}),
            "unit":               forms.Select(attrs={"class": "form-select"}),
            "product_type":       forms.Select(attrs={"class": "form-select"}),
        }

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cost_price"].required = True
        self.fields["cost_price"].help_text = (
            "What you paid per unit. Used to calculate your real profit."
        )
        # Only show units belonging to this organization.
        if organization is not None:
            self.fields["unit"].queryset = organization.units.all()
        self.fields["unit"].required = False

    def clean_price(self):
        price = self.cleaned_data.get("price")
        if price is not None and price < 0:
            raise forms.ValidationError("Price can't be negative.")
        return price

    def clean_cost_price(self):
        cost = self.cleaned_data.get("cost_price")
        if cost is not None and cost < 0:
            raise forms.ValidationError("Cost price can't be negative.")
        return cost

    def clean_stock_quantity(self):
        qty = self.cleaned_data.get("stock_quantity")
        if qty is not None and qty < 0:
            raise forms.ValidationError(
                "Opening stock can't be negative. Use a stock adjustment "
                "to record shrinkage."
            )
        return qty

    def clean(self):
        data = super().clean()
        product_type = data.get("product_type")
        stock = data.get("stock_quantity")
        if product_type == "service" and stock:
            raise forms.ValidationError(
                "Services have no stock. Leave stock at 0."
            )
        return data


class ReceiveStockForm(forms.Form):
    """Record a delivery of stock. Unchanged from the last delivery."""

    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label="Product",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    quantity = forms.IntegerField(
        min_value=1,
        label="Quantity received",
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 1}),
    )
    unit_cost = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=0,
        label="Cost per unit",
        help_text="What you paid, or will pay, for ONE unit on this delivery.",
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    supplier = forms.ModelChoiceField(
        queryset=Supplier.objects.none(), required=False, label="Supplier",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    paid_now = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False,
        initial=0, label="Paid now",
        help_text=(
            "Cash or mobile money you handed over on delivery. "
            "Leave 0 if you will pay later."
        ),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )

    def __init__(self, *args, **kwargs):
        self.organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)
        if self.organization:
            self.fields["product"].queryset = (
                Product.objects
                .filter(organization=self.organization, product_type="goods")
                .order_by("name")
            )
            self.fields["supplier"].queryset = (
                Supplier.objects
                .filter(organization=self.organization, is_active=True)
                .order_by("name")
            )

    def clean(self):
        data = super().clean()
        qty = data.get("quantity")
        cost = data.get("unit_cost")
        paid = data.get("paid_now") or Decimal("0")
        supplier = data.get("supplier")

        if qty is None or cost is None:
            return data

        total = qty * cost
        if paid > total:
            self.add_error(
                "paid_now",
                f"You can't pay more than this delivery costs (MK{total:,.0f}).",
            )
        elif paid < total and supplier is None:
            self.add_error(
                "supplier",
                "Choose the supplier so the unpaid part is recorded as owed.",
            )
        return data


# =============================================================================
# PRD-03 — Stock adjustments
# =============================================================================

class StockAdjustmentForm(forms.Form):
    """
    Form for a single stock adjustment.

    The user picks `adjustment_type` (increase / decrease), a positive
    `quantity`, and a `reason`. The view turns decrease into a negative
    signed quantity before calling `services.create_stock_adjustment()`.

    `product` queryset is scoped to the current organization and to
    non-service products — services have no stock to adjust.
    """

    ADJUSTMENT_TYPES = [
        ("decrease", "Decrease (damage, theft, expiry, wastage)"),
        ("increase", "Increase (found, correction upward)"),
    ]

    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    adjustment_type = forms.ChoiceField(
        choices=ADJUSTMENT_TYPES,
        widget=forms.RadioSelect,
    )
    quantity = forms.IntegerField(
        min_value=1,
        help_text="Enter a positive number. The decrease/increase radio picks the direction.",
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 1}),
    )
    reason = forms.ChoiceField(
        choices=StockMovement.ADJUSTMENT_REASONS,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        help_text="Optional context for the audit trail.",
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        if organization is not None:
            self.fields["product"].queryset = (
                Product.objects
                .filter(organization=organization)
                .exclude(product_type="service")
                .order_by("name")
            )

    def clean(self):
        data = super().clean()
        product = data.get("product")
        adjustment_type = data.get("adjustment_type")
        qty = data.get("quantity")

        if product is None or adjustment_type is None or qty is None:
            return data

        # Decrease can't drop stock below zero. This is a UX check so
        # the user sees the message on the form; the service repeats it
        # under a row lock for the concurrent case.
        if adjustment_type == "decrease" and qty > product.stock_quantity:
            self.add_error(
                "quantity",
                f"You can't decrease {product.name} by {qty}; "
                f"only {product.stock_quantity} in stock.",
            )

        return data

    def signed_quantity(self) -> int:
        """Return the quantity with the sign the service expects."""
        qty = self.cleaned_data["quantity"]
        return qty if self.cleaned_data["adjustment_type"] == "increase" else -qty


# =============================================================================
# PRD-07 — Product import
# =============================================================================

class ProductImportForm(forms.Form):
    """Upload a CSV of products to create/update."""

    file = forms.FileField(
        widget=forms.FileInput(attrs={"class": "form-control", "accept": ".csv"}),
        help_text=(
            "CSV file. Required columns: name, price, cost_price. "
            "Optional: sku, category, stock_quantity, low_stock_threshold, "
            "barcode, unit, product_type."
        ),
    )

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith(".csv"):
            raise forms.ValidationError(
                "Only CSV files are supported. Save your spreadsheet as "
                "'CSV UTF-8' and try again."
            )
        if f.size > 5 * 1024 * 1024:
            raise forms.ValidationError("File is too large (max 5 MB).")
        return f
from django import forms

from core.forms import BootstrapFormMixin

from .forms import _check_image
from .models import EmployeeRequest, ExpenseRequest, Membership, Task


class ExpenseRequestForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ExpenseRequest
        fields = ["amount", "category", "description", "receipt"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError("The amount must be more than zero.")
        return amount

    def clean_category(self):
        return " ".join(self.cleaned_data["category"].split())

    def clean_receipt(self):
        return _check_image(self.cleaned_data.get("receipt"), "receipt")


class EmployeeRequestForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = EmployeeRequest
        fields = ["request_type", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}


class TaskAssignForm(BootstrapFormMixin, forms.Form):
    membership = forms.ModelChoiceField(queryset=Membership.objects.none(), label="Assign to")
    title = forms.CharField(max_length=200)
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, organization, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["membership"]
        field.queryset = Membership.objects.filter(organization=organization, is_active=True).select_related("user")
        field.label_from_instance = lambda m: m.user.username

    def save(self, *, created_by):
        data = self.cleaned_data
        return Task.objects.create(
            membership=data["membership"], title=data["title"], description=data["description"],
            due_date=data["due_date"], created_by=created_by,
        )
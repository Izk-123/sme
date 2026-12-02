"""
Expense views: list (with filters), add, edit, void.

There is no delete (EXP-03): voiding keeps the row, who voided it and why.
Voiding saves through the ORM, so the supplier signals refresh the balance.

Roles: owner and accountant. Write views also need an active subscription.
"""
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Q, Sum
from django.urls import reverse_lazy
from django.views.generic import CreateView, ListView, UpdateView

from core.permissions import (
    OrganizationMixin,
    RoleRequiredMixin,
    SubscriptionWriteRequiredMixin,
)
from suppliers.models import Supplier

from .forms import ExpenseForm, ExpenseVoidForm
from .models import Expense, ExpenseCategory


class ExpenseMixin(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin):
    allowed_roles = ["owner", "accountant"]

    def get_queryset(self):
        # Active expenses only: voided ones can't be edited or voided again.
        return (
            Expense.objects
            .filter(organization=self.get_organization())
            .select_related("category", "supplier")
        )


def _parse_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


class ExpenseListView(ExpenseMixin, ListView):
    template_name = "expenses/expense_list.html"
    context_object_name = "expenses"
    paginate_by = 20

    def get_queryset(self):
        org = self.get_organization()
        get = self.request.GET

        # all_objects so voided rows CAN be shown, but hidden unless asked.
        qs = (
            Expense.all_objects.filter(organization=org)
            .select_related("category", "supplier")
            .order_by("-date", "-id")
        )
        if get.get("show") != "all":
            qs = qs.filter(is_void=False)

        q = (get.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(description__icontains=q)
                | Q(supplier__name__icontains=q)
                | Q(category__name__icontains=q)
            )
        if (get.get("category") or "").isdigit():
            qs = qs.filter(category_id=get["category"])
        if (get.get("supplier") or "").isdigit():
            qs = qs.filter(supplier_id=get["supplier"])

        start, end = _parse_date(get.get("from")), _parse_date(get.get("to"))
        if start:
            qs = qs.filter(date__gte=start)
        if end:
            qs = qs.filter(date__lte=end)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.get_organization()
        get = self.request.GET
        # Total of the filtered ACTIVE expenses (voided never count).
        context["total"] = (
            self.object_list.filter(is_void=False).aggregate(t=Sum("amount"))["t"] or 0
        )
        context["categories"] = ExpenseCategory.objects.filter(organization=org)
        context["suppliers"] = Supplier.objects.filter(organization=org).order_by("name")
        context["showing_all"] = get.get("show") == "all"
        context["filters"] = {
            k: get.get(k, "") for k in ("q", "category", "supplier", "from", "to")
        }
        return context


class ExpenseCreateView(ExpenseMixin, SubscriptionWriteRequiredMixin, CreateView):
    template_name = "expenses/expense_form.html"
    form_class = ExpenseForm
    success_url = reverse_lazy("expense_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        form.instance.organization = self.get_organization()
        form.instance.created_by = self.request.user
        messages.success(self.request, "Expense recorded.")
        return super().form_valid(form)


class ExpenseUpdateView(ExpenseMixin, SubscriptionWriteRequiredMixin, UpdateView):
    """Fix a typo without voiding. Supplier balances refresh via signals."""

    template_name = "expenses/expense_form.html"
    form_class = ExpenseForm
    success_url = reverse_lazy("expense_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, "Expense updated.")
        return super().form_valid(form)


class ExpenseVoidView(ExpenseMixin, SubscriptionWriteRequiredMixin, UpdateView):
    """Replaces the old hard delete. Asks for a reason, keeps the row."""

    template_name = "expenses/expense_confirm_void.html"
    form_class = ExpenseVoidForm
    success_url = reverse_lazy("expense_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        messages.success(self.request, "Expense voided. It no longer counts in your reports.")
        return super().form_valid(form)
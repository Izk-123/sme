"""
Customer and repayment views.

Access:
    CustomerMixin = login + role (owner, accountant) + organization.
    Write views add SubscriptionWriteRequiredMixin.
    Cashiers may ADD a customer (so a credit sale can be recorded at the
    counter) but cannot see balances, edit, or record repayments.

Repayment safety:
    PaymentCreateView runs in one transaction, locks the customer, rejects
    overpayment, saves the payment, then calls refresh_customer() which
    rebuilds the allocations and recomputes the balance. Balances are never
    adjusted with += / -= (SDD §4.3).
"""
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from core.permissions import (
    OrganizationMixin,
    RoleRequiredMixin,
    SubscriptionWriteRequiredMixin,
)

from .forms import CustomerForm, PaymentForm
from .models import Customer, Payment
from .services import open_items, refresh_customer


class CustomerMixin(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin):
    allowed_roles = ["owner", "accountant"]

    def get_queryset(self):
        return (
            Customer.objects
            .filter(organization=self.get_organization())
            .order_by("name")
        )


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------

class CustomerListView(CustomerMixin, ListView):
    template_name = "customers/customer_list.html"
    context_object_name = "customers"
    paginate_by = 20

    def get_queryset(self):
        qs = super().get_queryset()

        # Inactive hidden by default; ?show=all reveals them.
        if self.request.GET.get("show") != "all":
            qs = qs.filter(is_active=True)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(phone__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.get_organization()
        context["showing_all"] = self.request.GET.get("show") == "all"
        context["search_query"] = (self.request.GET.get("q") or "").strip()
        context["inactive_count"] = Customer.objects.filter(
            organization=org, is_active=False,
        ).count()
        # Total owed across the customers in this (unpaginated) result.
        context["total_owed"] = (
            self.object_list.filter(outstanding_balance__gt=0)
            .aggregate(t=Sum("outstanding_balance"))["t"] or 0
        )
        return context


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------

class CustomerDetailView(CustomerMixin, DetailView):
    template_name = "customers/customer_detail.html"
    context_object_name = "customer"

    def get_queryset(self):
        return Customer.objects.filter(organization=self.get_organization())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.get_organization()
        customer = self.object

        context["sales"] = customer.sales.filter(organization=org).order_by("-created_at")
        context["payments"] = customer.payments.filter(organization=org).order_by("-created_at")

        # What is still owed, after repayments are applied oldest-first.
        # open_sales is a list of (sale, open_amount) tuples:
        #   {% for sale, amount in open_sales %} ... {% endfor %}
        items = open_items(customer)
        context["opening_open"] = items.opening_open
        context["open_sales"] = items.sales

        # Self-check: warn if the cached balance disagrees with history.
        context["balance_mismatch"] = (
            customer.calculate_balance() != customer.outstanding_balance
        )
        return context


# ---------------------------------------------------------------------------
# Create / edit / deactivate
# ---------------------------------------------------------------------------

class CustomerCreateView(CustomerMixin, SubscriptionWriteRequiredMixin, CreateView):
    model = Customer
    form_class = CustomerForm
    template_name = "customers/customer_form.html"
    success_url = reverse_lazy("customer_list")
    # Cashiers can add customers at the counter (credit sales need one).
    allowed_roles = ["owner", "accountant", "cashier"]

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        form.instance.organization = self.get_organization()
        response = super().form_valid(form)
        refresh_customer(self.object)  # applies the opening balance
        messages.success(self.request, f"Customer “{self.object.name}” added.")
        return response


class CustomerUpdateView(CustomerMixin, SubscriptionWriteRequiredMixin, UpdateView):
    """CRD-04: edit a customer. Inactive customers stay editable (that is how you reactivate)."""

    model = Customer
    form_class = CustomerForm
    template_name = "customers/customer_form.html"

    def get_queryset(self):
        return Customer.objects.filter(organization=self.get_organization())

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    def get_success_url(self):
        return reverse("customer_detail", args=[self.object.pk])

    @transaction.atomic
    def form_valid(self, form):
        response = super().form_valid(form)
        # A changed opening balance must flow into the balance and the allocations.
        refresh_customer(self.object)
        messages.success(self.request, f"Customer “{self.object.name}” updated.")
        return response


class CustomerToggleActiveView(CustomerMixin, SubscriptionWriteRequiredMixin, View):
    """Deactivate / reactivate. Never deletes (CRD-04)."""

    def post(self, request, pk):
        customer = get_object_or_404(
            Customer, pk=pk, organization=self.get_organization(),
        )
        customer.is_active = not customer.is_active
        customer.save(update_fields=["is_active"])

        if customer.is_active:
            messages.success(request, f"“{customer.name}” reactivated.")
        elif customer.outstanding_balance > 0:
            messages.warning(
                request,
                f"“{customer.name}” deactivated, but still owes "
                f"MK{customer.outstanding_balance:,.2f}. You can still record "
                f"their repayments.",
            )
        else:
            messages.success(request, f"“{customer.name}” deactivated. Their history is kept.")
        return redirect("customer_detail", pk=customer.pk)


# ---------------------------------------------------------------------------
# Repayments
# ---------------------------------------------------------------------------

class PaymentCreateView(CustomerMixin, SubscriptionWriteRequiredMixin, CreateView):
    model = Payment
    form_class = PaymentForm
    template_name = "customers/payment_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        customer_id = self.request.GET.get("customer")
        if customer_id and customer_id.isdigit() and Customer.objects.filter(
            pk=customer_id, organization=self.get_organization(),
        ).exists():
            initial["customer"] = customer_id
        return initial

    def get_success_url(self):
        return reverse("customer_detail", args=[self.object.customer_id])

    @transaction.atomic
    def form_valid(self, form):
        org = self.get_organization()

        # Lock first, then judge the balance, so two simultaneous
        # repayments cannot both pass the overpayment check.
        customer = Customer.objects.select_for_update().get(
            pk=form.cleaned_data["customer"].pk, organization=org,
        )
        balance = customer.calculate_balance()
        if form.cleaned_data["amount"] > balance:
            form.add_error(
                "amount",
                f"This is more than {customer.name} owes (MK{balance:,.2f}).",
            )
            return self.form_invalid(form)

        form.instance.organization = org
        form.instance.created_by = self.request.user
        # We refresh explicitly below (loudly), so tell the signal to skip.
        form.instance._skip_signal_refresh = True
        response = super().form_valid(form)

        # Rebuild allocations and recompute the balance from source.
        refresh_customer(customer)

        messages.success(
            self.request,
            f"Payment of MK{form.instance.amount:,.2f} recorded for {customer.name}.",
        )
        return response
"""
Supplier views: list, detail, create, edit, payments.

Multi-tenancy: every lookup that takes an ID from the request is filtered
by the current organization. Supplier.objects.get(pk=...) alone would be a
cross-tenant bug.
"""
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import Coalesce
from django.urls import reverse_lazy
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from core.permissions import (
    OrganizationMixin,
    RoleRequiredMixin,
    SubscriptionWriteRequiredMixin,
)

from .forms import SupplierForm, SupplierPaymentForm
from .models import Supplier, SupplierPayment


class SupplierMixin(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin):
    allowed_roles = ["owner", "accountant"]

    def get_queryset(self):
        # Active AND inactive; list view narrows it, pickers filter on their own.
        return (
            Supplier.objects
            .filter(organization=self.get_organization())
            .order_by("name")
        )


# ---------------------------------------------------------------------------
# List / detail / create / update
# ---------------------------------------------------------------------------

class SupplierListView(SupplierMixin, ListView):
    template_name = "suppliers/supplier_list.html"
    context_object_name = "suppliers"
    paginate_by = 20

    def get_queryset(self):
        qs = super().get_queryset()

        if self.request.GET.get("show") != "all":
            qs = qs.filter(is_active=True)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(name__icontains=q) | Q(phone__icontains=q) | Q(email__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_inactive"] = self.request.GET.get("show") == "all"
        context["search_query"] = (self.request.GET.get("q") or "").strip()
        # Total you owe across this (unpaginated) result.
        context["total_payable"] = (
            self.object_list.filter(outstanding_balance__gt=0)
            .aggregate(t=Sum("outstanding_balance"))["t"] or Decimal("0.00")
        )
        return context


class SupplierDetailView(SupplierMixin, DetailView):
    model = Supplier
    template_name = "suppliers/supplier_detail.html"
    context_object_name = "supplier"

    PURCHASES_PER_PAGE = 20
    EXPENSES_PER_PAGE = 20
    PAYMENTS_PER_PAGE = 20

    def get_queryset(self):
        return Supplier.objects.filter(organization=self.get_organization())

    def _paginate(self, queryset, param_name, per_page):
        """Each section paginates independently."""
        paginator = Paginator(queryset, per_page)
        page = self.request.GET.get(param_name, 1)
        try:
            return paginator.page(page)
        except PageNotAnInteger:
            return paginator.page(1)
        except EmptyPage:
            return paginator.page(paginator.num_pages)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        supplier = self.object

        purchases_qs = (
            supplier.stock_movements.filter(movement_type="purchase")
            .select_related("product").order_by("-created_at")
        )
        expenses_qs = supplier.expenses.select_related("category").order_by("-date", "-id")
        payments_qs = supplier.payments.order_by("-date", "-id")

        context["purchases"] = self._paginate(purchases_qs, "purchases_page", self.PURCHASES_PER_PAGE)
        context["expenses"] = self._paginate(expenses_qs, "expenses_page", self.EXPENSES_PER_PAGE)
        context["payments"] = self._paginate(payments_qs, "payments_page", self.PAYMENTS_PER_PAGE)

        # Totals over the FULL history (not the current page). These must
        # match Supplier.calculate_balance() exactly.
        line_cost = Coalesce(
            F("unit_cost"), F("product__cost_price"),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        )
        stock_total = purchases_qs.aggregate(t=Sum(ExpressionWrapper(
            F("quantity") * line_cost,
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )))["t"] or Decimal("0.00")
        expense_total = (
            expenses_qs.filter(on_credit=True).aggregate(t=Sum("amount"))["t"]
            or Decimal("0.00")
        )
        payments_total = payments_qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")

        context["stock_total"] = stock_total
        context["expense_total"] = expense_total
        context["payments_total"] = payments_total
        context["combined_total"] = stock_total + expense_total

        # Free self-check: the figures above already give the true balance.
        # If the cached number disagrees, the page can warn instead of
        # showing a wrong "You owe".
        computed = supplier.opening_balance + stock_total + expense_total - payments_total
        context["computed_balance"] = computed
        context["balance_mismatch"] = computed != supplier.outstanding_balance

        # Negative balance = we hold credit with this supplier.
        context["is_credit"] = supplier.outstanding_balance < 0
        return context


class SupplierCreateView(SupplierMixin, SubscriptionWriteRequiredMixin, CreateView):
    model = Supplier
    form_class = SupplierForm
    template_name = "suppliers/supplier_form.html"
    success_url = reverse_lazy("supplier_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        form.instance.organization = self.get_organization()
        response = super().form_valid(form)
        self.object.update_balance()  # opening balance shows immediately
        messages.success(self.request, f'Supplier "{self.object.name}" added.')
        return response


class SupplierUpdateView(SupplierMixin, SubscriptionWriteRequiredMixin, UpdateView):
    model = Supplier
    form_class = SupplierForm
    template_name = "suppliers/supplier_form.html"

    def get_queryset(self):
        # Inactive suppliers stay editable: that is where reactivation happens.
        return Supplier.objects.filter(organization=self.get_organization())

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    def get_success_url(self):
        return reverse_lazy("supplier_detail", kwargs={"pk": self.object.pk})

    @transaction.atomic
    def form_valid(self, form):
        response = super().form_valid(form)
        self.object.update_balance()  # a changed opening balance flows through
        messages.success(self.request, f'Supplier "{self.object.name}" updated.')
        return response


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------

class SupplierPaymentListView(SupplierMixin, ListView):
    template_name = "suppliers/payment_list.html"
    context_object_name = "payments"
    paginate_by = 20

    def get_queryset(self):
        qs = (
            SupplierPayment.objects
            .filter(organization=self.get_organization())
            .select_related("supplier")
            .order_by("-date", "-id")
        )

        supplier_id = self.request.GET.get("supplier")
        if supplier_id and supplier_id.isdigit():
            qs = qs.filter(supplier_id=supplier_id)

        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(supplier__name__icontains=q) | Q(reference__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["all_suppliers"] = (
            Supplier.objects.filter(organization=self.get_organization()).order_by("name")
        )
        context["current_supplier"] = self.request.GET.get("supplier", "")
        context["search_query"] = (self.request.GET.get("q") or "").strip()
        return context


class SupplierPaymentCreateView(SupplierMixin, SubscriptionWriteRequiredMixin, CreateView):
    template_name = "suppliers/payment_form.html"
    form_class = SupplierPaymentForm
    success_url = reverse_lazy("supplier_payment_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.get_organization()
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        supplier_id = self.request.GET.get("supplier")
        if supplier_id and supplier_id.isdigit():
            initial["supplier"] = supplier_id
        return initial

    @transaction.atomic
    def form_valid(self, form):
        form.instance.organization = self.get_organization()
        form.instance.created_by = self.request.user
        response = super().form_valid(form)

        # Recompute now (loudly, inside this transaction) and judge the
        # AFTER balance. The old code compared against a stale pre-save
        # value. Overpaying is allowed (prepayments and refunds are real).
        supplier = self.object.supplier
        balance = supplier.update_balance()
        if balance < 0:
            messages.info(
                self.request,
                f"Payment recorded. You now have MK{abs(balance):,.2f} credit with "
                f"{supplier.name} (you paid more than was owed).",
            )
        else:
            messages.success(self.request, "Payment recorded.")
        return response
"""
Customer admin.

Customers are never deleted (CRD-04): delete is blocked. Money fields are
read-only or protected so the ledger can only be changed in ways that
trigger a balance refresh.
"""
from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline

from .models import Customer, Payment
from .services import refresh_customer


class PaymentInline(TabularInline):
    """History only. Corrections are made on the Payment page, which refreshes the balance."""

    model = Payment
    extra = 0
    can_delete = False
    fields = ("created_at", "amount", "payment_method", "reference", "created_by")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Customer)
class CustomerAdmin(ModelAdmin):
    list_display = (
        "name", "organization", "phone",
        "opening_balance", "outstanding_balance", "is_active",
    )
    list_filter = ("organization", "is_active")
    search_fields = ("name", "phone")
    readonly_fields = ("outstanding_balance", "created_at")
    inlines = [PaymentInline]

    def has_delete_permission(self, request, obj=None):
        return False  # deactivate instead

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # An edited opening balance must reach the cached balance.
        refresh_customer(obj)


@admin.register(Payment)
class PaymentAdmin(ModelAdmin):
    list_display = ("customer", "amount", "payment_method", "created_at", "created_by")
    list_filter = ("payment_method", "organization", "created_at")
    search_fields = ("customer__name", "reference")
    readonly_fields = ("created_at", "created_by")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        # post_save/post_delete signals refresh the customer's balance.
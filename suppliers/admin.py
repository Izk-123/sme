"""
Supplier admin.

Suppliers are never deleted: that would erase the link to every historical
debt. Deactivation is the only supported path, so delete is blocked here.
The cached balance is read-only and refreshed on every admin save.
"""
from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Supplier, SupplierPayment


@admin.register(Supplier)
class SupplierAdmin(ModelAdmin):
    list_display = (
        "name", "organization", "phone", "email",
        "outstanding_balance", "opening_balance", "is_active",
    )
    list_filter = ("organization", "is_active")
    search_fields = ("name", "phone", "email")
    readonly_fields = ("outstanding_balance",)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # There is no signal on Supplier itself, so an edited
        # opening_balance must be pushed through explicitly.
        obj.update_balance()


@admin.register(SupplierPayment)
class SupplierPaymentAdmin(ModelAdmin):
    list_display = ("date", "supplier", "amount", "method", "reference", "organization")
    list_filter = ("organization", "method", "date")
    search_fields = ("supplier__name", "reference")
    list_select_related = ("supplier", "organization")
    readonly_fields = ("created_at", "created_by")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        # suppliers.signals refreshes the balance on save and delete.
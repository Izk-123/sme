"""
Expense admin. Expenses are never deleted: void them in the app, or tick
"is void" here. Void details are read-only so the audit trail can't be edited.
"""
from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Expense, ExpenseCategory


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(ModelAdmin):
    list_display = ("name", "organization")
    list_filter = ("organization",)
    search_fields = ("name",)


@admin.register(Expense)
class ExpenseAdmin(ModelAdmin):
    list_display = (
        "date", "organization", "category", "amount", "supplier",
        "on_credit", "payment_method", "is_void", "created_by",
    )
    list_filter = (
        "organization", "is_void", "on_credit", "payment_method", "category", "date",
    )
    search_fields = ("description", "supplier__name")
    list_select_related = ("category", "supplier", "organization")
    readonly_fields = ("created_at", "created_by", "voided_at", "voided_by")

    def get_queryset(self, request):
        # The default manager hides voided rows; the admin must see them.
        qs = Expense.all_objects.select_related("category", "supplier", "organization")
        ordering = self.get_ordering(request)
        return qs.order_by(*ordering) if ordering else qs

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        if obj.is_void and not obj.voided_at:
            from django.utils import timezone
            obj.voided_at, obj.voided_by = timezone.now(), request.user
        super().save_model(request, obj, form, change)
from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline

from .models import Invoice, Payment, ReminderLog, Subscription, SubscriptionPlan


class PaymentInline(TabularInline):
    model = Payment
    extra = 0
    can_delete = False
    readonly_fields = ("amount", "payment_method", "transaction_ref", "status", "created_at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(ModelAdmin):
    list_display = ("name", "slug", "price_monthly", "max_users", "max_products",
                    "max_transactions_month", "is_active", "sort_order")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Subscription)
class SubscriptionAdmin(ModelAdmin):
    list_display = ("organization", "plan", "status", "billing_period", "trial_end",
                    "current_period_end", "grace_end", "taste_used")
    list_filter = ("status", "plan", "billing_period")
    search_fields = ("organization__name",)
    autocomplete_fields = ("organization", "plan")
    readonly_fields = ("created_at", "updated_at")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(ModelAdmin):
    list_display = ("invoice_number", "subscription", "amount", "status", "period_start", "period_end")
    list_filter = ("status",)
    search_fields = ("invoice_number", "subscription__organization__name")
    inlines = [PaymentInline]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(ModelAdmin):
    list_display = ("invoice", "amount", "payment_method", "status", "created_at")
    list_filter = ("payment_method", "status")
    search_fields = ("invoice__invoice_number", "transaction_ref")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReminderLog)
class ReminderLogAdmin(ModelAdmin):
    list_display = ("subscription", "kind", "due_date", "sent_at")
    list_filter = ("kind",)

    def has_add_permission(self, request):
        return False
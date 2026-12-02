from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import PaymentTransaction


@admin.register(PaymentTransaction)
class PaymentTransactionAdmin(ModelAdmin):
    """
    Read-only. A hand-edited status, amount or `applied` flag would corrupt the
    audit trail or cause a double extension. Fix real problems with a manual
    payment on the Subscription instead.
    """

    list_display = ("tx_ref", "subscription", "plan", "billing_period", "amount",
                    "currency", "status", "applied", "created_at")
    list_filter = ("status", "applied", "provider", "billing_period")
    search_fields = ("tx_ref", "subscription__organization__name")

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
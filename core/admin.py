"""
Admin registrations for the core app.

`NotificationSetting` was removed from core/models.py when notification
preferences moved to `accounts.NotificationPreference`. Its admin lives
in accounts/admin.py — do not re-register it here.
"""
from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import AuditLog, DailySummaryLog, Notification


@admin.register(Notification)
class NotificationAdmin(ModelAdmin):
    list_display = ("recipient", "title", "level", "is_read", "created_at")
    list_filter = ("level", "is_read")
    search_fields = ("recipient__username", "title")


@admin.register(AuditLog)
class AuditLogAdmin(ModelAdmin):
    """
    Read-only. The model itself refuses edits and deletes, so even a
    superuser cannot rewrite history. The only removal path is
    AuditLog.objects.purge_older_than(days), used by the retention job.
    """

    list_display = ("created_at", "organization", "actor_label", "action", "summary", "ip_address")
    list_filter = ("action", "organization")
    search_fields = ("actor_label", "summary", "target_id")
    date_hierarchy = "created_at"
    list_per_page = 100

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DailySummaryLog)
class DailySummaryLogAdmin(ModelAdmin):
    list_display = ("summary_date", "organization", "recipient", "channels", "sent_at")
    list_filter = ("summary_date", "channels")

    def has_add_permission(self, request):
        return False
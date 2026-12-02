from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Organization


@admin.register(Organization)
class OrganizationAdmin(ModelAdmin):
    list_display = (
        "name", "business_type", "business_size", "currency",
        "city", "onboarding_completed", "created_at",
    )
    list_filter = (
        "business_type", "business_size", "currency",
        "onboarding_completed",
    )
    search_fields = ("name", "city", "phone_number")
    readonly_fields = ("created_at",)
    list_per_page = 50
    date_hierarchy = "created_at"

    fieldsets = (
        ("Identity", {
            "fields": ("name", "business_type", "business_size", "currency"),
        }),
        ("Onboarding", {
            "fields": ("onboarding_completed", "enabled_modules"),
            "description": (
                "onboarding_completed is set by the wizard, not here. "
                "Set it manually only for a support backfill of pre-"
                "wizard accounts (see deployment notes)."
            ),
        }),
        ("Contact", {
            "fields": ("address", "city", "phone_number"),
        }),
        ("Timestamps", {
            "fields": ("created_at",),
            "classes": ("collapse",),
        }),
    )
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from unfold.admin import ModelAdmin, TabularInline

from core.audit import record
from core.models import AuditAction

from .models import (
    AttendanceRecord, EmployeeProfile, EmployeeRequest, ExpenseRequest, IdentityDocument, Invitation,
    Membership, NotificationPreference, PhoneNumber, Role, Task, User, UserPreference, UserProfile,
)


# =============================================================================
# Inlines
# =============================================================================

class UserProfileInline(TabularInline):
    model = UserProfile
    extra = 0
    fields = ("first_name", "middle_name", "last_name", "preferred_name",
              "email_verified", "email_address_verified", "preferred_verification_channel")
    # Proof flags change only through verification or the logged support actions below.
    readonly_fields = ("email_verified", "email_address_verified")


class PhoneNumberInline(TabularInline):
    model = PhoneNumber
    extra = 0
    readonly_fields = ("is_verified", "verified_at")


class IdentityDocumentInline(TabularInline):
    """Read-only and masked: the full document number is never shown (ACCT-52)."""

    model = IdentityDocument
    extra = 0
    can_delete = False
    fields = ("document_type", "masked_number", "is_verified", "expiry_date")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class MembershipInline(TabularInline):
    model = Membership
    fk_name = "user"
    extra = 0


# =============================================================================
# User
# =============================================================================

@admin.register(User)
class UserAdmin(DjangoUserAdmin, ModelAdmin):
    list_display = ("username", "email", "email_verified_column", "is_staff", "is_active", "must_change_password")
    list_filter = ("is_staff", "is_active")
    search_fields = ("username", "email", "email_normalized")
    readonly_fields = ("email_normalized",)
    inlines = [UserProfileInline, PhoneNumberInline, IdentityDocumentInline, MembershipInline]
    fieldsets = DjangoUserAdmin.fieldsets + (("Account", {"fields": ("must_change_password", "email_normalized")}),)

    @admin.display(description="Email proven", boolean=True)
    def email_verified_column(self, obj):
        """True when the ADDRESS is proven (email link), not just the contact confirmed."""
        profile = getattr(obj, "profile", None)
        return bool(profile and profile.email_address_verified)


# =============================================================================
# UserProfile and the logged support actions
# =============================================================================

@admin.register(UserProfile)
class UserProfileAdmin(ModelAdmin):
    list_display = ("user", "display_name_column", "email_verified", "email_address_verified", "preferred_verification_channel")
    list_filter = ("email_verified", "email_address_verified", "preferred_verification_channel", "country")
    search_fields = ("user__username", "user__email", "first_name", "last_name", "preferred_name")
    autocomplete_fields = ("user",)
    readonly_fields = ("created_at", "updated_at")
    actions = ["mark_email_address_verified", "clear_email_address_verified"]

    fieldsets = (
        ("Identity", {"fields": ("user", "first_name", "middle_name", "last_name", "preferred_name",
                                 "date_of_birth", "gender", "profile_photo")}),
        ("Contact", {"fields": ("address", "city", "district", "country")}),
        ("Verification", {
            "fields": ("email_verified", "email_address_verified", "preferred_verification_channel"),
            "description": (
                "<strong>email_verified</strong>: the contact was confirmed by any channel (lifts the soft gate).<br>"
                "<strong>email_address_verified</strong>: the EMAIL ADDRESS was proven by an email link. "
                "Required for Google linking. WhatsApp never sets it."
            ),
        }),
        ("Timestamps", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Name")
    def display_name_column(self, obj):
        return obj.display_name

    # ---- Support actions. Each profile changed is logged in Django's admin history AND
    # ---- in the ChumaFlow audit log (queryset.update() records neither).

    def _apply(self, request, queryset, *, proven, note):
        changed = 0
        for profile in queryset.select_related("user"):
            if profile.email_address_verified == proven and (not proven or profile.email_verified):
                continue
            profile.email_address_verified = proven
            fields = ["email_address_verified"]
            if proven and not profile.email_verified:
                profile.email_verified = True        # a support-verified address also lifts the gate
                fields.append("email_verified")
            profile.save(update_fields=fields)

            self.log_change(request, profile, f"Support: {note}")
            record(AuditAction.SUPPORT_ACTION, request=request, target=profile.user,
                   organization=profile.user.memberships.values_list("organization_id", flat=True).first(),
                   summary=f"Support: {note} for {profile.user.username}",
                   changes={"flag": "email_address_verified", "to": proven})
            changed += 1
        return changed

    @admin.action(description="✓ Mark email address as verified (support, after an identity check)")
    def mark_email_address_verified(self, request, queryset):
        n = self._apply(request, queryset, proven=True, note="email address marked as verified")
        self.message_user(request, f"Marked {n} profile(s) as verified. Recorded in the audit log.")

    @admin.action(description="✗ Clear email address verification (debugging only)")
    def clear_email_address_verified(self, request, queryset):
        n = self._apply(request, queryset, proven=False, note="email address verification cleared")
        self.message_user(request, f"Cleared {n} profile(s). Recorded in the audit log.")


# =============================================================================
# Membership, Role, Invitation
# =============================================================================

@admin.register(Membership)
class MembershipAdmin(ModelAdmin):
    list_display = ("user", "organization", "role", "is_active", "joined_at")
    list_filter = ("organization", "role", "is_active")
    autocomplete_fields = ("user", "organization", "role")
    search_fields = ("user__username", "organization__name")
    # Role and status changes made here are audited by core.audit_signals.


@admin.register(Role)
class RoleAdmin(ModelAdmin):
    """A system role's slug drives core.permissions, so system roles are locked."""

    list_display = ("name", "slug", "organization", "is_system")
    list_filter = ("organization", "is_system")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}

    def get_readonly_fields(self, request, obj=None):
        return ("name", "slug", "organization", "is_system") if obj and obj.is_system else ()

    def has_delete_permission(self, request, obj=None):
        return not (obj and obj.is_system)


@admin.register(Invitation)
class InvitationAdmin(ModelAdmin):
    list_display = ("full_name", "organization", "role", "status", "created_at", "expires_at")
    list_filter = ("organization", "status")
    readonly_fields = ("token", "accepted_by", "accepted_at")


# =============================================================================
# Employee data and preferences
# =============================================================================

@admin.register(EmployeeProfile)
class EmployeeProfileAdmin(ModelAdmin):
    list_display = ("membership", "job_title", "department", "status")
    list_filter = ("status", "department")
    autocomplete_fields = ("membership", "manager")


@admin.register(UserPreference)
class UserPreferenceAdmin(ModelAdmin):
    list_display = ("user", "theme", "language", "timezone", "compact_mode")
    search_fields = ("user__username",)


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(ModelAdmin):
    list_display = ("user", "daily_sales_summary", "sale_alerts", "low_stock_alert", "push_notifications", "email_notifications")
    search_fields = ("user__username",)


@admin.register(Task)
class TaskAdmin(ModelAdmin):
    list_display = ("title", "membership", "due_date", "is_completed", "created_by", "created_at")
    list_filter = ("is_completed", "due_date")
    search_fields = ("title", "description", "membership__user__username")
    autocomplete_fields = ("membership", "created_by")
    date_hierarchy = "created_at"


@admin.register(ExpenseRequest)
class ExpenseRequestAdmin(ModelAdmin):
    list_display = ("membership", "amount", "category", "status", "reviewed_by", "created_at")
    list_filter = ("status", "category")
    search_fields = ("membership__user__username", "description", "category")
    autocomplete_fields = ("membership", "reviewed_by")
    readonly_fields = ("created_at",)
    date_hierarchy = "created_at"


@admin.register(EmployeeRequest)
class EmployeeRequestAdmin(ModelAdmin):
    list_display = ("membership", "request_type", "status", "reviewed_by", "created_at")
    list_filter = ("status", "request_type")
    search_fields = ("membership__user__username", "description")
    autocomplete_fields = ("membership", "reviewed_by")
    readonly_fields = ("created_at",)
    date_hierarchy = "created_at"


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(ModelAdmin):
    list_display = ("membership", "date", "status", "check_in", "check_out")
    list_filter = ("status", "date")
    search_fields = ("membership__user__username",)
    autocomplete_fields = ("membership",)
    date_hierarchy = "date"
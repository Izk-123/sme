from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.db import IntegrityError, transaction
from unfold.admin import ModelAdmin, TabularInline

from core.audit import record
from core.models import AuditAction

from .models import (
    AttendanceRecord, DeletionRequest, EmployeeProfile, EmployeeRequest, ExpenseRequest, IdentityDocument,
    Invitation, Membership, NotificationPreference, PhoneNumber, Role, Task, User, UserDevice,
    UserPreference, UserProfile,
)


# =============================================================================
# Inlines
# =============================================================================

class UserProfileInline(TabularInline):
    model = UserProfile
    extra = 0
    fields = ("first_name", "middle_name", "last_name", "preferred_name", "email_verified", "preferred_verification_channel")
    readonly_fields = ("email_verified",)       # changes only through verification or the logged support actions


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
# User, with the logged support actions
# =============================================================================

@admin.register(User)
class UserAdmin(DjangoUserAdmin, ModelAdmin):
    list_display = ("username", "email", "email_address_verified", "is_staff", "is_active", "must_change_password")
    list_filter = ("is_staff", "is_active", "email_address_verified")
    search_fields = ("username", "email", "email_normalized")
    readonly_fields = ("email_normalized", "email_address_verified")
    inlines = [UserProfileInline, PhoneNumberInline, IdentityDocumentInline, MembershipInline]
    fieldsets = DjangoUserAdmin.fieldsets + (
        ("Account", {"fields": ("must_change_password", "email_normalized", "email_address_verified")}),
    )
    actions = ["mark_email_address_verified", "clear_email_address_verified"]

    def _apply(self, request, queryset, *, proven, note):
        """Each account changed is logged in Django's admin history AND the audit log (queryset.update() records neither)."""
        changed = 0
        for user in queryset.select_related("profile"):
            if user.email_address_verified == proven or (proven and not user.email_normalized):
                continue
            user.email_address_verified = proven
            try:
                with transaction.atomic():
                    user.save(update_fields=["email_address_verified"])
            except IntegrityError:
                self.message_user(request, f"{user.username}: that address is already proven on another account.", level="error")
                continue
            profile = getattr(user, "profile", None)
            if proven and profile and not profile.email_verified:
                profile.email_verified = True            # a support-verified address also lifts the gate
                profile.save(update_fields=["email_verified"])
            self.log_change(request, user, f"Support: {note}")
            record(AuditAction.SUPPORT_ACTION, request=request, target=user,
                   organization=user.memberships.values_list("organization_id", flat=True).first(),
                   summary=f"Support: {note} for {user.username}", changes={"flag": "email_address_verified", "to": proven})
            changed += 1
        return changed

    @admin.action(description="✓ Mark email address as verified (support, after an identity check)")
    def mark_email_address_verified(self, request, queryset):
        n = self._apply(request, queryset, proven=True, note="email address marked as verified")
        self.message_user(request, f"Marked {n} account(s) as verified. Recorded in the audit log.")

    @admin.action(description="✗ Clear email address verification (debugging only)")
    def clear_email_address_verified(self, request, queryset):
        n = self._apply(request, queryset, proven=False, note="email address verification cleared")
        self.message_user(request, f"Cleared {n} account(s). Recorded in the audit log.")


@admin.register(UserProfile)
class UserProfileAdmin(ModelAdmin):
    list_display = ("user", "display_name_column", "email_verified", "preferred_verification_channel")
    list_filter = ("email_verified", "preferred_verification_channel", "country")
    search_fields = ("user__username", "user__email", "first_name", "last_name", "preferred_name")
    autocomplete_fields = ("user",)
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        ("Identity", {"fields": ("user", "first_name", "middle_name", "last_name", "preferred_name",
                                 "date_of_birth", "gender", "profile_photo")}),
        ("Contact", {"fields": ("address", "city", "district", "country")}),
        ("Verification", {
            "fields": ("email_verified", "preferred_verification_channel"),
            "description": "email_verified: the contact was confirmed by any channel. Proof of the email ADDRESS is on the User (support action there).",
        }),
        ("Timestamps", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Name")
    def display_name_column(self, obj):
        return obj.display_name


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
# Devices and deletion requests (read-only)
# =============================================================================

@admin.register(UserDevice)
class UserDeviceAdmin(ModelAdmin):
    list_display = ("user", "label", "ip_address", "created_at", "last_seen_at")
    search_fields = ("user__username", "label")

    def has_add_permission(self, request):
        return False


@admin.register(DeletionRequest)
class DeletionRequestAdmin(ModelAdmin):
    list_display = ("username_snapshot", "status", "close_business", "requested_at", "execute_after", "completed_at")
    list_filter = ("status", "close_business")
    readonly_fields = [f.name for f in DeletionRequest._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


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
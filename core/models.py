"""
Core data: notifications, per-user notification settings, the audit log and
the daily-summary ledger.

AuditLog is APPEND-ONLY (SRS ADM-03, SDD §11.3): rows can be created but not
edited or deleted through the ORM. The only removal path is
AuditLog.objects.purge_older_than(days), used by the retention command.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from organizations.models import Organization


# =============================================================================
# Notifications
# =============================================================================

class Notification(models.Model):
    """
    One notification for one user. Consumed by core.consumers over the
    WebSocket and by the notification list in templates.

    Index (recipient, is_read, created_at) covers "my unread count" and "my
    latest notifications". Read ones are pruned by `prune_notifications`.
    """

    LEVEL_CHOICES = [
        ("info", "Info"), ("success", "Success"),
        ("warning", "Warning"), ("danger", "Danger"),
    ]

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications",
    )
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default="info")
    url = models.CharField(max_length=500, blank=True, help_text="Where a click should go.")
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["recipient", "is_read", "created_at"], name="core_notif_recipient_idx"),
        ]

    def __str__(self):
        return f"{self.recipient}: {self.title}"


class NotificationSetting(models.Model):
    """
    A user's notification choices for ONE business (SRS ENG-09: per business and
    user, easy opt-out). A missing row means "all defaults on", so jobs use
    lookup() and never create rows just by reading.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_settings",
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="notification_settings",
    )
    daily_summary = models.BooleanField(
        default=True, help_text="Receive the end-of-day summary of sales, profit and debts.",
    )
    summary_in_app = models.BooleanField(default=True, help_text="Show the summary in the app.")
    summary_email = models.BooleanField(
        default=True, help_text="Also email the summary (paid plans only).",
    )
    sale_alerts = models.BooleanField(
        default=True, help_text="A notice whenever a staff member records a sale.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "organization"], name="uniq_notification_setting"),
        ]

    def __str__(self):
        return f"Settings: {self.user} @ {self.organization}"

    @classmethod
    def lookup(cls, user, organization):
        """Saved settings, or an UNSAVED default instance. Never writes."""
        found = cls.objects.filter(user=user, organization=organization).first()
        return found or cls(user=user, organization=organization)

    @classmethod
    def for_user(cls, user, organization):
        """Saved settings, created on first use (for the settings page)."""
        obj, _ = cls.objects.get_or_create(user=user, organization=organization)
        return obj


# =============================================================================
# Audit log (ADM-03)
# =============================================================================

class AuditAction(models.TextChoices):
    LOGIN = "login", "Signed in"
    LOGOUT = "logout", "Signed out"
    LOGIN_FAILED = "login_failed", "Failed sign-in"
    MEMBER_ADDED = "member_added", "Team member added"
    ROLE_CHANGED = "role_changed", "Role changed"
    MEMBER_STATUS = "member_status", "Team member switched on/off"
    EXPENSE_VOIDED = "expense_voided", "Expense voided"
    STOCK_ADJUSTED = "stock_adjusted", "Stock adjusted"
    EXPORT = "export", "Data exported"
    IMPORT = "import", "Data imported"
    PLAN_CHANGED = "plan_changed", "Plan changed"
    SUBSCRIPTION_STATUS = "subscription_status", "Subscription status changed"
    CONTACT_VERIFIED = "contact_verified", "Contact confirmed"
    CONTACT_CHANGED = "contact_changed", "Contact details changed"
    PASSWORD_CHANGED = "password_changed", "Password changed"
    ACCESS_RESET = "access_reset", "Access reset issued"
    INVITATION_CREATED = "invitation_created", "Invitation created"
    INVITATION_ACCEPTED = "invitation_accepted", "Invitation accepted"
    INVITATION_REVOKED = "invitation_revoked", "Invitation revoked"
    SIGNIN_METHOD_LINKED = "signin_method_linked", "Sign-in method linked"
    SUPPORT_ACTION = "support_action", "Support action"


class ImmutableAuditError(Exception):
    """Raised on any attempt to edit or delete audit history."""


class AuditQuerySet(models.QuerySet):
    """Blocks bulk edits and deletes. purge_older_than() is the one allowed removal."""

    def update(self, **kwargs):
        raise ImmutableAuditError("Audit log rows cannot be edited.")

    def delete(self):
        raise ImmutableAuditError("Audit log rows cannot be deleted. Use purge_older_than().")

    def purge_older_than(self, days):
        """Retention: remove entries older than `days`. Returns the Django delete() result."""
        cutoff = timezone.now() - timedelta(days=days)
        return models.QuerySet.delete(self.filter(created_at__lt=cutoff))


class AuditLog(models.Model):
    """
    Who did what, when, from where. `actor_label` is a snapshot, so the entry
    still reads correctly after the user is deleted. Failed sign-ins have no
    organization (the sign-in never got that far); they are visible in the admin only.
    """

    organization = models.ForeignKey(
        Organization, null=True, blank=True, on_delete=models.CASCADE, related_name="+",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    actor_label = models.CharField(max_length=120, blank=True)
    action = models.CharField(max_length=30, choices=AuditAction.choices)
    target_type = models.CharField(max_length=50, blank=True)
    target_id = models.CharField(max_length=40, blank=True)
    summary = models.CharField(max_length=255)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="audit_org_created_idx"),
            models.Index(fields=["organization", "action", "-created_at"], name="audit_org_action_idx"),
        ]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action}: {self.summary}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableAuditError("Audit log rows cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableAuditError("Audit log rows cannot be deleted.")


# =============================================================================
# Daily summary ledger (NOT-03)
# =============================================================================

class DailySummaryLog(models.Model):
    """
    One row per (business, recipient, day). The unique key makes the daily job
    safe to run twice: a second run finds the row and sends nothing (SDD §8.7).
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    summary_date = models.DateField()
    channels = models.CharField(max_length=40, blank=True, help_text="e.g. 'app,email'")
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "recipient", "summary_date"], name="uniq_daily_summary_per_day",
            ),
        ]
        ordering = ["-summary_date"]

    def __str__(self):
        return f"{self.summary_date} -> {self.recipient} ({self.channels})"
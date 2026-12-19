import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from ..phones import to_e164

INVITATION_VALID_DAYS = 7     # SRS ACCT-62


def _generate_token():
    return secrets.token_urlsafe(32)


class InvitationQuerySet(models.QuerySet):
    def pending(self):
        """Unused and not expired. These count as seats in the plan's user limit (ACCT-65)."""
        return self.filter(status="pending", expires_at__gt=timezone.now())


class Invitation(models.Model):
    """
    An owner-issued, single-use link to join a business. The owner shares it however they reach
    the person. Created only through accounts.services.create_invitation() (plan limit included).
    """

    STATUS_CHOICES = [("pending", "Pending"), ("accepted", "Accepted"), ("expired", "Expired"), ("revoked", "Revoked")]

    organization = models.ForeignKey("organizations.Organization", on_delete=models.CASCADE, related_name="invitations")
    role = models.ForeignKey("accounts.Role", on_delete=models.PROTECT)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="invitations_sent")
    full_name = models.CharField(max_length=200)
    phone_number = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    token = models.CharField(max_length=64, unique=True, default=_generate_token)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="invitations_accepted")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status"], name="inv_org_status_idx")]

    def __str__(self):
        return f"Invite: {self.full_name} -> {self.organization} ({self.status})"

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(days=INVITATION_VALID_DAYS)
        if self.phone_number:
            self.phone_number = to_e164(self.phone_number) or self.phone_number
        super().save(*args, **kwargs)

    @property
    def is_valid(self):
        return self.status == "pending" and self.expires_at > timezone.now()
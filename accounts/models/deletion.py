from django.conf import settings
from django.db import models
from django.db.models import Q


class DeletionRequest(models.Model):
    """
    An account-deletion request with a grace period (ACCT-92). Executing it ANONYMISES the user
    (the row stays, so history keeps its attribution) and, if close_business is set, closes
    businesses the user solely owns. Business records are retained.
    """

    STATUS_CHOICES = [("pending", "Pending"), ("cancelled", "Cancelled"), ("completed", "Completed")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="deletion_requests")
    username_snapshot = models.CharField(max_length=150)        # readable in the admin after anonymising
    close_business = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    requested_at = models.DateTimeField(auto_now_add=True)
    execute_after = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(fields=["user"], condition=Q(status="pending"), name="uniq_pending_deletion_per_user"),
        ]

    def __str__(self):
        return f"{self.username_snapshot} ({self.status})"
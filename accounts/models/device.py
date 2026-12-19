from django.conf import settings
from django.db import models
from django.utils import timezone


class UserDevice(models.Model):
    """
    One signed-in browser or phone (ACCT-17): a row per live session. Signing a device out
    deletes its session, so it is signed out on its very next request.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="devices")
    session_key = models.CharField(max_length=40, unique=True)
    label = models.CharField(max_length=120, blank=True, help_text="e.g. 'Chrome on Android'")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-last_seen_at"]

    def __str__(self):
        return f"{self.user} - {self.label}"
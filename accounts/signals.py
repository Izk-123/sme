import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from core.audit import client_ip

from .models import NotificationPreference, UserPreference
from .services import send_security_alert

User = get_user_model()
logger = logging.getLogger(__name__)


@receiver(post_save, sender=User)
def create_user_preferences(sender, instance, created, **kwargs):
    if created:
        UserPreference.objects.get_or_create(user=instance)
        NotificationPreference.objects.get_or_create(user=instance)


@receiver(user_logged_in)
def alert_on_new_location(sender, request, user, **kwargs):
    """
    New-sign-in alert (ACCT-54): tell the user when their account is used from an address
    that has never signed in before. History comes from the audit log. Entries from the last
    10 seconds are ignored, so the result doesn't depend on which receiver ran first.
    """
    try:
        from core.models import AuditAction, AuditLog

        ip = client_ip(request) if request is not None else None
        if not ip:
            return
        history = AuditLog.objects.filter(
            actor=user, action=AuditAction.LOGIN, created_at__lt=timezone.now() - timedelta(seconds=10),
        )
        if history.exists() and not history.filter(ip_address=ip).exists():
            send_security_alert(user, kind="new_login", detail=ip)
    except Exception:
        logger.exception("New-location alert failed for user %s", getattr(user, "pk", None))
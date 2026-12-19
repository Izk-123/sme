"""
Per-user preferences: appearance/locale (UserPreference) and notification opt-ins
(NotificationPreference). Both are one-to-one with User and created by the post_save
signal in accounts/signals.py.
"""
from django.conf import settings
from django.db import models


class UserPreference(models.Model):
    THEME_CHOICES = [("system", "System"), ("light", "Light"), ("dark", "Dark")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="preferences")
    theme = models.CharField(max_length=20, choices=THEME_CHOICES, default="system")
    language = models.CharField(max_length=10, default="en")
    timezone = models.CharField(max_length=100, default="Africa/Blantyre")
    compact_mode = models.BooleanField(default=False)

    # First-login guidance (core.views.GetStartedActionView flips these).
    tour_seen = models.BooleanField(default=False)                 # welcome modal finished, skipped or closed
    getting_started_dismissed = models.BooleanField(default=False)  # checklist hidden by the owner

    def __str__(self):
        return f"{self.user.username} preferences"


class NotificationPreference(models.Model):
    """Per-user channel and event opt-ins (ENG-09). Read by the daily summary, alerts and sale pings."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preferences")

    # Sales alerts
    daily_sales_summary = models.BooleanField(default=True)
    sale_alerts = models.BooleanField(default=True, help_text="A notice whenever a staff member records a sale (owners).")
    # Inventory alerts
    low_stock_alert = models.BooleanField(default=True)
    out_of_stock_alert = models.BooleanField(default=True)
    # Customer alerts
    payment_overdue = models.BooleanField(default=True)
    customer_payment_received = models.BooleanField(default=True)
    # Security alerts
    new_login_alert = models.BooleanField(default=True)
    password_changed_alert = models.BooleanField(default=True)
    # Channels
    push_notifications = models.BooleanField(default=True)
    email_notifications = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user.username} notification settings"
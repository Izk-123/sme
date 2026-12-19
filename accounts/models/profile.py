from django.conf import settings
from django.db import models


class UserProfile(models.Model):
    """Personal identity information, kept off User on purpose. Everything is optional."""

    GENDER_CHOICES = [("male", "Male"), ("female", "Female")]
    # Keep in sync with accounts.verification.CHANNEL_EMAIL / CHANNEL_WHATSAPP.
    VERIFICATION_CHANNEL_CHOICES = [("email", "Email"), ("whatsapp", "WhatsApp")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    first_name = models.CharField(max_length=150, blank=True)
    middle_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    preferred_name = models.CharField(max_length=150, blank=True, help_text="What to display instead of the full name, if set.")
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=20, choices=GENDER_CHOICES, blank=True)
    profile_photo = models.ImageField(upload_to="profile_photos/", null=True, blank=True)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, blank=True)
    district = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, default="Malawi", blank=True)

    # "The account's contact was confirmed" by EITHER channel (email or WhatsApp). It lifts the
    # soft verification gate. Proof of the EMAIL ADDRESS itself is User.email_address_verified.
    email_verified = models.BooleanField(
        default=False, help_text="Contact confirmed by any channel (email or WhatsApp). Lifts the soft gate.",
    )
    preferred_verification_channel = models.CharField(
        max_length=20, choices=VERIFICATION_CHANNEL_CHOICES, default="email",
        help_text="How the owner chose to receive their confirmation link at signup.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def email_address_verified(self):
        """Read-only. The proof lives on User (database-enforced uniqueness); templates keep working."""
        return self.user.email_address_verified

    @property
    def full_name(self):
        name = " ".join(p for p in [self.first_name, self.middle_name, self.last_name] if p)
        return name or self.user.username

    @property
    def display_name(self):
        return self.preferred_name or self.full_name

    def __str__(self):
        return self.display_name
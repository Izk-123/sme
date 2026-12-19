from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from ..email_normalization import normalize_email
from ..validators import validate_username


class User(AbstractUser):
    """
    Authentication only. Personal details, businesses and roles live in UserProfile,
    Membership and Role. Do not add business fields here.
    """

    must_change_password = models.BooleanField(default=False, help_text="Forces a password change on next sign-in.")

    # Canonical email for identity matching (Gmail dots, +tags, case). Kept in sync by save().
    email_normalized = models.CharField(max_length=254, blank=True, default="", db_index=True, editable=False)

    # PROOF that this account owns its email address (an email link, or Google). The database
    # allows one proven owner per address (uniq_proven_email), so two simultaneous
    # confirmations cannot both win. Two accounts may still CLAIM one address (ACCT-07).
    email_address_verified = models.BooleanField(
        default=False, help_text="The email address itself was proven. WhatsApp verification never sets this.",
    )

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(Lower("username"), name="uniq_username_ci"),          # ACCT-90
            models.UniqueConstraint(
                fields=["email_normalized"],
                condition=Q(email_address_verified=True) & ~Q(email_normalized=""),
                name="uniq_proven_email",
            ),
        ]

    def __str__(self):
        return self.username or self.email or f"User #{self.pk}"

    def clean(self):
        super().clean()
        # Username rules apply to NEW usernames and to changes; a legacy username that breaks
        # them stays editable as long as the username itself is left alone.
        if self.username and (
            not self.pk or User.objects.filter(pk=self.pk).exclude(username=self.username).exists()
        ):
            validate_username(self.username)

    def save(self, *args, **kwargs):
        """
        Keeps email_normalized in sync, and enforces one invariant: a proof belongs to the
        address it was given for, so changing the address clears it.
        """
        new_normalized = normalize_email(self.email)
        update_fields = kwargs.get("update_fields")
        touches_email = update_fields is None or "email" in update_fields

        if self.pk and touches_email and self.email_address_verified:
            old = type(self).objects.filter(pk=self.pk).values_list("email_normalized", flat=True).first()
            if old is not None and old != new_normalized:
                self.email_address_verified = False

        self.email_normalized = new_normalized
        if update_fields is not None and "email" in update_fields:
            kwargs["update_fields"] = {*update_fields, "email_normalized", "email_address_verified"}
        super().save(*args, **kwargs)

    # Deprecated shortcuts. Views use request.organization / request.membership.
    @property
    def organization(self):
        membership = self.memberships.filter(is_active=True).select_related("organization").first()
        return membership.organization if membership else None

    @property
    def role(self):
        membership = self.memberships.filter(is_active=True).select_related("role").first()
        return membership.role if membership else None
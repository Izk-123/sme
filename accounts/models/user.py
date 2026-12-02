from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower

from ..email_normalization import normalize_email
from ..validators import validate_username


class User(AbstractUser):
    """
    Authentication only. Personal details, businesses and roles live in UserProfile,
    Membership and Role. Do not add business fields here.
    """

    must_change_password = models.BooleanField(
        default=False, help_text="Forces a password change on next sign-in.",
    )
    # Canonical email for identity matching (Gmail dots, +tags, case). Kept in sync
    # by save(), so no caller has to remember to set it. Indexed, not unique: two
    # accounts may CLAIM the same address, only one may PROVE it (ACCT-07).
    email_normalized = models.CharField(max_length=254, blank=True, default="", db_index=True, editable=False)

    class Meta(AbstractUser.Meta):
        constraints = [
            # ACCT-90: "Alice" and "alice" can never both exist, whatever code path creates them.
            models.UniqueConstraint(Lower("username"), name="uniq_username_ci"),
        ]

    def __str__(self):
        return self.username or self.email or f"User #{self.pk}"

    def clean(self):
        super().clean()
        # Apply the username rules to NEW usernames and to changes. Legacy usernames that
        # break the rules stay editable as long as the username itself is left alone.
        if self.username and (
            not self.pk or User.objects.filter(pk=self.pk).exclude(username=self.username).exists()
        ):
            validate_username(self.username)

    def save(self, *args, **kwargs):
        self.email_normalized = normalize_email(self.email)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "email" in update_fields:
            kwargs["update_fields"] = {*update_fields, "email_normalized"}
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
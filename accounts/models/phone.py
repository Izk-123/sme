from django.conf import settings
from django.db import models, transaction
from django.db.models import Q

from ..phones import to_e164


class PhoneNumber(models.Model):
    """
    A user's phone number, stored as +265... (ACCT-91).

    The database enforces the rules (ACCT-90):
      * a VERIFIED number belongs to exactly one account (claims may overlap, proof may not);
      * one primary number per user; one row per (user, number).
    Changing a number clears its verified status (ACCT-51). Verification itself is in
    accounts.services.mark_phone_verified().
    """

    TYPE_CHOICES = [
        ("mobile", "Mobile"), ("whatsapp", "WhatsApp"),
        ("work", "Work"), ("alternative", "Alternative"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="phone_numbers")
    number = models.CharField(max_length=20)
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="mobile")
    is_primary = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_primary", "type"]
        constraints = [
            models.UniqueConstraint(fields=["user", "number"], name="uniq_phone_per_user"),
            models.UniqueConstraint(fields=["number"], condition=Q(is_verified=True), name="uniq_verified_phone"),
            models.UniqueConstraint(fields=["user"], condition=Q(is_primary=True), name="uniq_primary_phone_per_user"),
        ]

    def __str__(self):
        return f"{self.number} ({self.get_type_display()})"

    def save(self, *args, **kwargs):
        self.number = to_e164(self.number) or self.number
        update_fields = kwargs.get("update_fields")

        with transaction.atomic():
            if self.pk:
                old = PhoneNumber.objects.filter(pk=self.pk).values_list("number", flat=True).first()
                if old is not None and old != self.number:      # a different number is unproven
                    self.is_verified, self.verified_at = False, None
                    if update_fields is not None:
                        kwargs["update_fields"] = {*update_fields, "is_verified", "verified_at"}
            if self.is_primary:                                 # demote first: the constraint allows one
                PhoneNumber.objects.filter(user=self.user, is_primary=True).exclude(pk=self.pk).update(is_primary=False)
            super().save(*args, **kwargs)
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class Role(models.Model):
    """
    A role a Membership carries. System roles (organization=None) are shared by every
    business. What a role may DO is defined in core.permissions.ROLE_PERMISSIONS, keyed
    by slug, so a system role's slug is security-critical and is locked in the admin.
    """

    SYSTEM_ROLES = [
        ("owner", "Owner"), ("cashier", "Cashier"),
        ("stock_clerk", "Stock Clerk"), ("accountant", "Accountant"),
    ]

    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.CASCADE, related_name="roles",
        null=True, blank=True,
        help_text="Blank for shared system roles. Set for a custom role of one business.",
    )
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100)
    is_system = models.BooleanField(default=False, help_text="System roles can't be deleted or renamed.")
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "slug"], name="unique_role_slug_per_org"),
            # NULLs are distinct in SQL, so the constraint above lets two system "owner" roles
            # exist. This one closes that gap.
            models.UniqueConstraint(fields=["slug"], condition=Q(organization__isnull=True), name="unique_system_role_slug"),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        if self.is_system:
            raise ValidationError("System roles can't be deleted.")
        return super().delete(*args, **kwargs)

    @classmethod
    def get_system(cls, slug):
        """The shared system role for a slug (use when creating a Membership)."""
        return cls.objects.get(organization__isnull=True, slug=slug)
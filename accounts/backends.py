"""
Sign in with a phone number, an email address or a username (SRS ACCT-10 to 12).

One rule: find EVERY account the typed value could mean, then let the password
decide. Phone and email logins prefer the account where that value is verified.
Failures look identical and take about the same time whether or not an account
exists (a dummy hash is computed when there are no candidates).

Throttling lives here (not only in the form) so Django's admin login is covered too.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from core.audit import client_ip

from . import throttle
from .email_normalization import normalize_email
from .phones import phone_variants, to_e164


class IdentifierBackend(ModelBackend):
    MAX_CANDIDATES = 10

    @classmethod
    def candidates(cls, identifier):
        """Accounts this value could mean, best match first (verified contact wins)."""
        User = get_user_model()
        identifier = (identifier or "").strip()
        if not identifier:
            return []

        query = Q(username__iexact=identifier)
        normalized = normalize_email(identifier) if "@" in identifier else ""
        variants = phone_variants(identifier) if to_e164(identifier) else set()
        if normalized:
            query |= Q(email_normalized=normalized)
        if variants:
            query |= Q(phone_numbers__number__in=variants)

        users = list(
            User.objects.filter(query).distinct()
            .select_related("profile").prefetch_related("phone_numbers")[: cls.MAX_CANDIDATES]
        )

        def score(user):
            profile = getattr(user, "profile", None)
            if normalized and user.email_normalized == normalized and profile and profile.email_address_verified:
                return 1
            if variants and any(p.is_verified and p.number in variants for p in user.phone_numbers.all()):
                return 1
            return 0

        users.sort(key=score, reverse=True)
        return users

    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = (username or "").strip()
        if not identifier or password is None:
            return None

        ip = client_ip(request) if request is not None else None
        if throttle.login_blocked_for(identifier, ip):
            raise PermissionDenied          # Django treats this as "authentication failed"

        candidates = self.candidates(identifier)
        if not candidates:
            get_user_model()().set_password(password)   # same hashing work, so timing reveals nothing

        for user in candidates:
            if user.check_password(password) and self.user_can_authenticate(user):
                throttle.login_succeeded(identifier)
                return user

        throttle.login_failed(identifier, ip)
        return None
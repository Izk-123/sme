"""
django-allauth adapters.
  * ChumaFlowAccountAdapter closes allauth's own signup (ours is /signup/) and routes logins.
  * ChumaFlowSocialAdapter re-opens signup for Google and applies the linking rule (ACCT-30):
    a Google identity links to an existing account ONLY when that account's EMAIL was proven by
    an email link. A WhatsApp-verified phone proves the phone, not the inbox.
"""
import logging

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings as django_settings
from django.contrib import messages
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse

from core.audit import record
from core.models import AuditAction

from .models import User, UserProfile
from .services import generate_username

logger = logging.getLogger(__name__)


def normalize_email(email):
    return (email or "").strip().casefold()


class ChumaFlowAccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def get_login_redirect_url(self, request):
        return reverse("post_login_router")


class ChumaFlowSocialAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return True

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:                       # returning Google user
            return

        google_email = (sociallogin.user.email or "").strip()
        if not google_email or not any(getattr(ea, "verified", False) for ea in sociallogin.email_addresses):
            return                                         # nothing trustworthy to link on

        candidates = list(User.objects.filter(
            Q(email_normalized=normalize_email(google_email)) | Q(email__iexact=google_email)
        ))
        if not candidates:
            return                                         # a fresh signup

        # Two accounts may CLAIM one address; only a proven one may be linked. Prefer it.
        proven = [u for u in candidates if u.email_address_verified]
        if not proven:
            messages.warning(
                request,
                "An account with this email already exists, but its email hasn't been confirmed yet. "
                "Sign in with your password, open Settings > Security and confirm your email first. "
                "If you didn't create that account, contact support on WhatsApp.",
            )
            logger.info("Blocked Google link: no account with email %r has a proven address.", google_email)
            raise ImmediateHttpResponse(redirect("login"))

        existing = proven[0]
        sociallogin.connect(request, existing)
        record(AuditAction.SIGNIN_METHOD_LINKED, request=request, actor=existing, target=existing,
               organization=existing.memberships.values_list("organization_id", flat=True).first(),
               summary=f"Google sign-in linked to {existing.username}", changes={"provider": "google"})
        messages.success(request, "We linked your Google account to your existing ChumaFlow account.")
        self._notify_new_signin_method(existing)

    def populate_username(self, request, user):
        """A valid (3-30 characters, not phone-like or reserved), unused username from the email."""
        user.username = generate_username((user.email or "").split("@")[0])
        return user.username

    def save_user(self, request, sociallogin, form=None):
        """Top up the new profile from Google. Google proved the email, so the proof is set."""
        user = super().save_user(request, sociallogin, form)
        profile, _ = UserProfile.objects.get_or_create(user=user)

        changed = []
        for field in ("first_name", "last_name"):
            if not getattr(profile, field) and getattr(user, field):
                setattr(profile, field, getattr(user, field))
                changed.append(field)
        if not profile.email_verified:
            profile.email_verified = True
            changed.append("email_verified")
        if changed:
            profile.save(update_fields=changed)

        if not user.email_address_verified and user.email:
            user.email_address_verified = True
            try:
                with transaction.atomic():               # the database may refuse if a race gave it away
                    user.save(update_fields=["email_address_verified"])
            except IntegrityError:
                user.email_address_verified = False
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
        return user

    def _notify_new_signin_method(self, user):
        """Out-of-band notice (ACCT-32). A broken SMTP server must not abort the link."""
        if not user.email:
            return
        try:
            send_mail(
                subject="Google sign-in was connected to your ChumaFlow account",
                message=(
                    f"Hi {user.username},\n\nA Google sign-in was just linked to your ChumaFlow account "
                    f"({user.email}). From now on, that Google account signs you straight in.\n\n"
                    "If this wasn't you, sign in with your password and contact support immediately.\n\n- ChumaFlow"
                ),
                from_email=django_settings.DEFAULT_FROM_EMAIL, recipient_list=[user.email], fail_silently=True,
            )
        except Exception:
            logger.exception("Failed to send new-sign-in-method notice to user %s", user.pk)
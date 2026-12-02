"""
Account business rules. Views and forms stay thin and call these (SDD §2.2).

Sections: usernames, phones and contact verification, invitations, team,
security alerts, password reset.
Every function raises ServiceError (safe to show to the user) on a rule violation.
"""
import logging
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from core.audit import record
from core.models import AuditAction
from core.notifications import notify_user
from subscriptions.services import check_limit, get_subscription

from .email_normalization import normalize_email
from .models import (
    Invitation, Membership, NotificationPreference, PhoneNumber, Role, UserProfile,
)
from .phones import phone_variants, to_e164
from .validators import USERNAME_MAX, USERNAME_MIN, validate_username
from .verification import (
    CHANNEL_EMAIL, CHANNEL_WHATSAPP, send_reset_email, send_reset_whatsapp,
)

logger = logging.getLogger(__name__)
User = get_user_model()


class ServiceError(Exception):
    """A rule was broken. str(error) is a plain message that is safe to show."""


class InvitationError(ServiceError):
    pass


# =============================================================================
# Usernames
# =============================================================================

def generate_username(base):
    """A valid, free username from an email local part or a name (Google sign-in)."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "", base or "").strip("._-")[: USERNAME_MAX - 4]
    if not base or not base[0].isalpha():
        base = f"user{base}"[: USERNAME_MAX - 4]
    candidate, n = base, 1
    while True:
        try:
            validate_username(candidate)
            if not User.objects.filter(username__iexact=candidate).exists():
                return candidate
        except ValidationError:
            pass
        n += 1
        candidate = f"{base}{n}"


# =============================================================================
# Phones and contact verification (ACCT-21 to 23)
# =============================================================================

def mark_phone_verified(phone):
    """
    Prove a number. Refuses if another account already proved it; otherwise removes the
    same UNVERIFIED claim from every other account (ACCT-23), so the number has one owner.
    """
    if PhoneNumber.objects.filter(number=phone.number, is_verified=True).exclude(pk=phone.pk).exists():
        raise ServiceError("This phone number is already confirmed on another account. Contact support.")
    removed, _ = PhoneNumber.objects.filter(number=phone.number, is_verified=False).exclude(pk=phone.pk).delete()
    phone.is_verified, phone.verified_at = True, timezone.now()
    phone.save(update_fields=["is_verified", "verified_at"])
    return removed


@transaction.atomic
def confirm_contact(token):
    """
    Apply a verification link (accounts.verification.VerificationToken). Returns "email",
    "phone" or "account" for the message. The rules:
      * email link    -> proves the email address (if it is still the address on the account);
      * WhatsApp link -> proves that exact phone number and NEVER the email;
      * either way the contact is confirmed, which lifts the soft gate.
    """
    profile = UserProfile.objects.select_for_update().select_related("user").filter(user_id=token.user_id).first()
    if profile is None:
        raise ServiceError("That confirmation link isn't valid.")
    user = profile.user
    changed = set()
    kind = "account"

    if token.channel == CHANNEL_EMAIL:
        if token.email and token.email != user.email_normalized:
            raise ServiceError("That link was sent to an old email address. Request a new one from Settings.")
        if UserProfile.objects.filter(
            email_address_verified=True, user__email_normalized=user.email_normalized,
        ).exclude(pk=profile.pk).exists():
            raise ServiceError("This email address is already confirmed on another account. Contact support.")
        if not profile.email_address_verified:
            profile.email_address_verified = True
            changed.add("email_address_verified")
        kind = "email"

    elif token.channel == CHANNEL_WHATSAPP:
        phone = (
            PhoneNumber.objects.select_for_update()
            .filter(user=user, number__in=phone_variants(token.phone or "")).first()
        )
        if phone is None:
            raise ServiceError("That link was sent to a number that is no longer on your account. Request a new one.")
        mark_phone_verified(phone)
        kind = "phone"

    if not profile.email_verified:           # "contact confirmed" by any channel
        profile.email_verified = True
        changed.add("email_verified")
    if changed:
        profile.save(update_fields=list(changed))

    record(AuditAction.CONTACT_VERIFIED, actor=user, target=user,
           organization=user.memberships.values_list("organization_id", flat=True).first(),
           summary=f"{user.username} confirmed their {kind}", changes={"channel": token.channel})
    return kind


# =============================================================================
# Invitations (ACCT-61, 62, 65)
# =============================================================================

def _is_member(organization, phone, email):
    query = Q()
    if email:
        query |= Q(user__email_normalized=normalize_email(email))
    if phone:
        query |= Q(user__phone_numbers__number__in=phone_variants(phone))
    return bool(query) and Membership.objects.filter(organization=organization, is_active=True).filter(query).exists()


@transaction.atomic
def create_invitation(*, organization, role, invited_by, full_name, phone="", email=""):
    """
    The only way to create an invitation (the Team page and onboarding both use it).
    Pending invitations count as seats, so a Free owner cannot issue more than the plan allows.
    """
    ok, message = check_limit(organization, "users")
    if not ok:
        raise InvitationError(message)

    if role.slug == "owner":
        raise InvitationError("Owners can't be invited. Choose another role.")
    if role.organization_id not in (None, organization.pk):
        raise InvitationError("That role belongs to another business.")

    e164 = ""
    if phone:
        e164 = to_e164(phone)
        if e164 is None:
            raise InvitationError("That doesn't look like a Malawi mobile number. Try 088 123 4567.")
    if not (e164 or email):
        raise InvitationError("Provide a phone number or an email so they can be reached.")

    if _is_member(organization, e164, email):
        raise InvitationError("This person is already on your team.")
    same_contact = Q()
    if e164:
        same_contact |= Q(phone_number=e164)
    if email:
        same_contact |= Q(email__iexact=email)
    if Invitation.objects.pending().filter(organization=organization).filter(same_contact).exists():
        raise InvitationError("This person already has a pending invitation. Revoke it first to send a new one.")

    invitation = Invitation.objects.create(
        organization=organization, role=role, invited_by=invited_by,
        full_name=full_name, phone_number=e164, email=email,
    )
    record(AuditAction.INVITATION_CREATED, actor=invited_by, organization=organization, target=invitation,
           summary=f"Invited {full_name} as {role.slug}", changes={"role": role.slug})
    return invitation


@transaction.atomic
def revoke_invitation(invitation, *, by):
    if invitation.status != "pending":
        raise InvitationError("Only a pending invitation can be revoked.")
    invitation.status = "revoked"
    invitation.save(update_fields=["status"])
    record(AuditAction.INVITATION_REVOKED, actor=by, organization=invitation.organization, target=invitation,
           summary=f"Revoked the invitation for {invitation.full_name}")


@transaction.atomic
def accept_invitation(token, *, existing_user=None, username="", password=""):
    """
    Accept with a signed-in account (ACCT-61: one person, several businesses) or by creating
    a new one. Locks the invitation, so two tabs cannot both use it. Returns (user, membership).
    """
    invitation = (
        Invitation.objects.select_for_update().select_related("organization", "role").filter(token=token).first()
    )
    if invitation is None or not invitation.is_valid:
        raise InvitationError("This invitation has expired or was already used.")
    org = invitation.organization

    # The plan may have shrunk since the invitation was issued.
    limit = get_subscription(org).plan.get_limit("max_users")
    if limit is not None and org.memberships.filter(is_active=True).count() >= limit:
        raise InvitationError("This business has reached its plan's team limit. Ask the owner to upgrade.")

    if existing_user is not None:
        user = existing_user
        if Membership.objects.filter(user=user, organization=org).exists():
            raise InvitationError("You already belong to this business.")
    else:
        user = User.objects.create_user(username=username, email=invitation.email, password=password)
        UserProfile.objects.create(user=user, first_name=invitation.full_name)
        if invitation.phone_number:
            PhoneNumber.objects.create(user=user, number=invitation.phone_number, is_primary=True)

    membership = Membership.objects.create(user=user, organization=org, role=invitation.role, is_active=True)
    invitation.status, invitation.accepted_by, invitation.accepted_at = "accepted", user, timezone.now()
    invitation.save(update_fields=["status", "accepted_by", "accepted_at"])
    record(AuditAction.INVITATION_ACCEPTED, actor=user, organization=org, target=invitation,
           summary=f"{user.username} accepted the invitation as {invitation.role.slug}")
    return user, membership


# =============================================================================
# Team (ACCT-63)
# =============================================================================

@transaction.atomic
def set_membership_active(membership, active, *, by):
    """Switch a person on or off. Never deletes, never removes the last owner."""
    if membership.user_id == by.pk:
        raise ServiceError("You can't switch off your own access.")
    org = membership.organization
    locked = Membership.objects.select_for_update().select_related("role").get(pk=membership.pk)

    if active and not locked.is_active:
        if not get_subscription(org).can_write:
            raise ServiceError("Your subscription needs renewing before you can add team members back.")
        ok, message = check_limit(org, "users")
        if not ok:
            raise ServiceError(message)
    if not active and locked.role.slug == "owner":
        if not Membership.objects.filter(organization=org, role__slug="owner", is_active=True).exclude(pk=locked.pk).exists():
            raise ServiceError("A business must keep at least one active owner.")

    locked.is_active = active
    locked.save(update_fields=["is_active"])       # core.audit_signals records the change
    return locked


def change_role(membership, role, *, by):
    if membership.user_id == by.pk:
        raise ServiceError("You can't change your own role.")
    if membership.role.slug == "owner" or role.slug == "owner":
        raise ServiceError("Owner roles can only be changed by support.")
    if role.organization_id not in (None, membership.organization_id):
        raise ServiceError("That role belongs to another business.")
    if membership.role_id != role.pk:
        membership.role = role
        membership.save(update_fields=["role"])


# =============================================================================
# Security alerts (ACCT-54)
# =============================================================================

_ALERTS = {
    "new_login": ("new_login_alert", "New sign-in to your account",
                  "Your ChumaFlow account was just used from a new place ({detail}). If this wasn't you, change your password now."),
    "password_changed": ("password_changed_alert", "Your password was changed",
                         "The password for your ChumaFlow account was just changed. If this wasn't you, contact support now."),
}


def send_security_alert(user, *, kind, detail=""):
    """In-app notice, plus email when the user chose email notifications. Never raises."""
    try:
        flag, title, text = _ALERTS[kind]
        prefs = NotificationPreference.objects.filter(user=user).first()
        if prefs is not None and not getattr(prefs, flag):
            return
        message = text.format(detail=detail)
        notify_user(user, title, message, level="warning", url=reverse("settings"))
        if prefs is not None and prefs.email_notifications and user.email:
            send_mail(title, message, getattr(settings, "DEFAULT_FROM_EMAIL", None), [user.email], fail_silently=True)
    except Exception:
        logger.exception("Security alert %s failed for user %s", kind, getattr(user, "pk", None))


# =============================================================================
# Password reset (ACCT-43, 44)
# =============================================================================
# One-time links using Django's signed token: it dies when the password changes and
# after PASSWORD_RESET_TIMEOUT (3 days). A password is never shown on screen.

def make_reset_link(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    path = reverse("password_reset_confirm", kwargs={"uidb64": uid, "token": token})
    return f"{settings.BASE_URL.rstrip('/')}{path}"


def user_from_reset(uidb64, token):
    """The user for a valid link, else None."""
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uidb64)))
    except (User.DoesNotExist, ValueError, TypeError, OverflowError):
        return None
    return user if default_token_generator.check_token(user, token) else None


def send_reset_link(user):
    """Send ONLY to a VERIFIED contact of this account (email first, then phone). Returns True if sent."""
    url = make_reset_link(user)
    profile = getattr(user, "profile", None)
    if user.email and profile and profile.email_address_verified:
        return send_reset_email(user, url)
    phone = user.phone_numbers.filter(is_verified=True).order_by("-is_primary").first()
    return bool(phone) and send_reset_whatsapp(phone, url)


def request_password_reset(identifier):
    """Look up every account the value could mean and send each a link. The caller always shows the same reply."""
    from .backends import IdentifierBackend
    for user in IdentifierBackend.candidates(identifier):
        if user.is_active:
            send_reset_link(user)
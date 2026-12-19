"""
Data export and account deletion (SRS ACCT-92).
  * export_user_data: everything about the SIGNED-IN person, nothing about anyone else.
  * export_business_zip: the business's records as CSVs (SRS §12.2: export at any time).
  * Deletion ANONYMISES the user instead of deleting the row, so sales and other history keep
    their link. A sole owner must close the business too. A 30-day grace period lets the
    person change their mind.
  * Business records are RETAINED when a business is closed. Hard-purging them after the legal
    retention period is a deliberate, separate procedure, not automated here.
  * Audit entries about the user are kept (the security record) until AUDIT_RETENTION_DAYS.
"""
import io
import logging
import zipfile
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from core.audit import record
from core.models import AuditAction, AuditLog
from core.notifications import notify_user
from subscriptions.models import SubscriptionStatus
from subscriptions.services import get_subscription

from . import devices
from .models import DeletionRequest, EmployeeProfile, Invitation, Membership
from .services import ServiceError

logger = logging.getLogger(__name__)


# =============================================================================
# Export
# =============================================================================

def export_user_data(user):
    """A JSON-able dict of the person's own data. Identity numbers stay masked."""
    profile = getattr(user, "profile", None)
    preferences = getattr(user, "preferences", None)
    notification_prefs = getattr(user, "notification_preferences", None)
    iso = lambda value: value.isoformat() if value else None   # noqa: E731

    return {
        "exported_at": timezone.now().isoformat(),
        "account": {
            "username": user.username, "email": user.email, "email_confirmed": user.email_address_verified,
            "date_joined": iso(user.date_joined), "last_login": iso(user.last_login),
        },
        "profile": profile and {
            "first_name": profile.first_name, "middle_name": profile.middle_name, "last_name": profile.last_name,
            "preferred_name": profile.preferred_name, "date_of_birth": iso(profile.date_of_birth),
            "gender": profile.gender, "address": profile.address, "city": profile.city,
            "district": profile.district, "country": profile.country,
        },
        "phone_numbers": [
            {"number": p.number, "type": p.type, "primary": p.is_primary, "confirmed": p.is_verified}
            for p in user.phone_numbers.all()
        ],
        "identity_documents": [
            {"type": d.document_type, "number": d.masked_number, "issue_date": iso(d.issue_date),
             "expiry_date": iso(d.expiry_date), "verified": d.is_verified}
            for d in user.identity_documents.all()
        ],
        "businesses": [
            {"business": m.organization.name, "role": m.role.slug, "active": m.is_active, "joined": iso(m.joined_at)}
            for m in user.memberships.select_related("organization", "role")
        ],
        "preferences": preferences and {
            "theme": preferences.theme, "language": preferences.language,
            "timezone": preferences.timezone, "compact_mode": preferences.compact_mode,
        },
        "notification_preferences": notification_prefs and {
            f.name: getattr(notification_prefs, f.name)
            for f in notification_prefs._meta.fields if f.name not in ("id", "user")
        },
        "signed_in_devices": [
            {"device": d.label, "address": d.ip_address, "first_seen": iso(d.created_at), "last_seen": iso(d.last_seen_at)}
            for d in user.devices.all()
        ],
        "activity_log": list(
            AuditLog.objects.filter(actor=user).values("created_at", "action", "summary", "ip_address")[:1000]
        ),
    }


def export_business_zip(organization):
    """The business's CSVs in one ZIP (reuses the `export_all` command's writer)."""
    from sales.management.commands.export_all import Command as ExportAll

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        ExportAll()._export_one(archive, organization, subfolder=False)
    return buffer.getvalue()


# =============================================================================
# Deletion
# =============================================================================

def sole_owner_businesses(user):
    """Businesses where this user is the ONLY active owner."""
    sole = []
    for membership in user.memberships.filter(is_active=True, role__slug="owner").select_related("organization"):
        others = Membership.objects.filter(
            organization=membership.organization, role__slug="owner", is_active=True,
        ).exclude(user=user)
        if not others.exists():
            sole.append(membership.organization)
    return sole


@transaction.atomic
def request_deletion(user, *, close_business):
    existing = DeletionRequest.objects.filter(user=user, status="pending").first()
    if existing:
        return existing

    sole = sole_owner_businesses(user)
    if sole and not close_business:
        names = ", ".join(org.name for org in sole)
        raise ServiceError(
            f"You are the only owner of {names}. Tick 'close that business too', or contact support "
            "to hand ownership to someone else first."
        )

    days = int(getattr(settings, "DELETION_GRACE_DAYS", 30))
    deletion = DeletionRequest.objects.create(
        user=user, username_snapshot=user.username, close_business=close_business,
        execute_after=timezone.now() + timedelta(days=days),
    )
    record(AuditAction.DELETION_REQUESTED, actor=user, target=user,
           organization=user.memberships.values_list("organization_id", flat=True).first(),
           summary=f"{user.username} asked to delete their account", changes={"close_business": close_business})

    message = (
        f"Your ChumaFlow account will be deleted on {deletion.execute_after:%d %b %Y}. "
        "Sign in and choose 'Cancel deletion' in Settings > Privacy any time before then."
    )
    notify_user(user, "Account deletion scheduled", message, level="warning")
    if user.email:
        send_mail("Your ChumaFlow account will be deleted", message, getattr(settings, "DEFAULT_FROM_EMAIL", None),
                  [user.email], fail_silently=True)
    return deletion


@transaction.atomic
def cancel_deletion(user):
    updated = DeletionRequest.objects.filter(user=user, status="pending").update(status="cancelled")
    if updated:
        record(AuditAction.DELETION_CANCELLED, actor=user, target=user,
               summary=f"{user.username} cancelled their account deletion")
    return bool(updated)


def close_business(organization):
    """Close a business: cancel the subscription, switch everyone off, revoke open invitations. Records are RETAINED."""
    subscription = get_subscription(organization)
    subscription.status = SubscriptionStatus.CANCELLED
    subscription._audit_system = True
    subscription.save(update_fields=["status", "updated_at"])

    Invitation.objects.filter(organization=organization, status="pending").update(status="revoked")
    for membership in Membership.objects.filter(organization=organization, is_active=True):
        membership.is_active = False
        membership.save(update_fields=["is_active"])         # keeps the audit trail

    record(AuditAction.BUSINESS_CLOSED, system=True, organization=organization,
           summary=f"{organization.name} was closed at the owner's request. Records are retained.")


def anonymise_user(user):
    """Remove personal data and access; keep the row so history keeps its attribution."""
    with transaction.atomic():
        for document in user.identity_documents.all():
            if document.document_photo:
                document.document_photo.delete(save=False)
            document.delete()

        profile = getattr(user, "profile", None)
        if profile is not None:
            if profile.profile_photo:
                profile.profile_photo.delete(save=False)
            for field in ("first_name", "middle_name", "last_name", "preferred_name", "address", "city", "district"):
                setattr(profile, field, "")
            profile.date_of_birth, profile.gender, profile.email_verified = None, "", False
            profile.save()

        EmployeeProfile.objects.filter(membership__user=user).update(emergency_contact_name="", emergency_contact_phone="")
        user.phone_numbers.all().delete()
        user.notifications.all().delete()
        if hasattr(user, "socialaccount_set"):
            user.socialaccount_set.all().delete()
        devices.sign_out_all_devices(user)

        for membership in user.memberships.filter(is_active=True):
            membership.is_active = False
            membership.save(update_fields=["is_active"])

        user.username = f"deleted-{user.pk}"
        user.email = ""
        user.first_name = user.last_name = ""
        user.email_address_verified = False
        user.is_active = False
        user.set_unusable_password()
        user.save()


def process_due_requests(now=None):
    """Execute every pending request whose grace period ended. Run daily. Returns a Counter."""
    now = now or timezone.now()
    stats = Counter()
    for deletion in DeletionRequest.objects.select_related("user").filter(status="pending", execute_after__lte=now):
        try:
            with transaction.atomic():
                user = deletion.user
                sole = sole_owner_businesses(user)
                if sole and not deletion.close_business:     # became a sole owner after asking
                    stats["blocked"] += 1
                    continue
                for organization in sole:
                    close_business(organization)
                anonymise_user(user)
                deletion.status, deletion.completed_at = "completed", now
                deletion.save(update_fields=["status", "completed_at"])
                record(AuditAction.ACCOUNT_DELETED, system=True,
                       summary=f"Account {deletion.username_snapshot} was deleted at the person's request")
            stats["completed"] += 1
        except Exception:
            logger.exception("Deletion request %s failed", deletion.pk)
            stats["failed"] += 1
    return stats
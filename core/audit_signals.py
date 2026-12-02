"""
Automatic audit entries (SRS ADM-03): sign-ins, team and role changes, expense
voids, stock adjustments, plan changes. Attached by signals so the views
themselves need no changes.

Every handler is wrapped in _safe(): an audit problem must never break a login
or a business action.

Senders are lazy "app.Model" strings, so importing this module never imports
other apps' models early.
"""
import functools
import logging

from django.apps import apps
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .audit import record
from .models import AuditAction

logger = logging.getLogger(__name__)


def _safe(handler):
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except Exception:
            logger.exception("Audit handler %s failed", handler.__name__)
    return wrapper


def _snapshot(sender, instance, *fields):
    """The row's CURRENT stored values (before this save), or None for a new row."""
    if not instance.pk:
        return None
    return sender._base_manager.filter(pk=instance.pk).values(*fields).first()


# =============================================================================
# Authentication
# =============================================================================

@receiver(user_logged_in)
@_safe
def on_login(sender, request, user, **kwargs):
    org_id = user.memberships.filter(is_active=True).values_list("organization_id", flat=True).first()
    record(AuditAction.LOGIN, request=request, actor=user, organization=org_id, summary="Signed in")


@receiver(user_logged_out)
@_safe
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        org_id = user.memberships.filter(is_active=True).values_list("organization_id", flat=True).first()
        record(AuditAction.LOGOUT, request=request, actor=user, organization=org_id, summary="Signed out")


@receiver(user_login_failed)
@_safe
def on_login_failed(sender, credentials, request=None, **kwargs):
    # Never read credentials["password"]. Only the identifier is kept.
    identifier = ((credentials or {}).get("username") or (credentials or {}).get("email") or "")[:120]
    record(
        AuditAction.LOGIN_FAILED, request=request, system=True, actor_label=identifier,
        summary=f"Failed sign-in for {identifier or 'unknown'}",
    )


# =============================================================================
# Team: members and roles
# =============================================================================

def _role_slug(role_id):
    Role = apps.get_model("accounts", "Role")
    return Role._base_manager.filter(pk=role_id).values_list("slug", flat=True).first() or "?"


@receiver(pre_save, sender="accounts.Membership")
@_safe
def capture_membership(sender, instance, **kwargs):
    instance._audit_old = _snapshot(sender, instance, "role_id", "is_active")


@receiver(post_save, sender="accounts.Membership")
@_safe
def on_membership_saved(sender, instance, created, **kwargs):
    who = _label_for(instance.user)
    if created:
        slug = _role_slug(instance.role_id)
        record(AuditAction.MEMBER_ADDED, target=instance, summary=f"{who} added as {slug}",
               changes={"role": slug})
        return

    old = getattr(instance, "_audit_old", None)
    if not old:
        return
    if old["role_id"] != instance.role_id:
        before, after = _role_slug(old["role_id"]), _role_slug(instance.role_id)
        record(AuditAction.ROLE_CHANGED, target=instance,
               summary=f"{who}: role changed from {before} to {after}",
               changes={"from": before, "to": after})
    if old["is_active"] != instance.is_active:
        state = "switched on" if instance.is_active else "switched off"
        record(AuditAction.MEMBER_STATUS, target=instance, summary=f"{who} {state}",
               changes={"is_active": instance.is_active})


def _label_for(user):
    return (getattr(user, "email", "") or user.get_username())[:120]


# =============================================================================
# Subscription: plan and status changes
# =============================================================================

@receiver(pre_save, sender="subscriptions.Subscription")
@_safe
def capture_subscription(sender, instance, **kwargs):
    instance._audit_old = _snapshot(sender, instance, "plan_id", "status")


@receiver(post_save, sender="subscriptions.Subscription")
@_safe
def on_subscription_saved(sender, instance, created, **kwargs):
    old = getattr(instance, "_audit_old", None)
    if created or not old:
        return

    # Services set _audit_system when the PLATFORM made the change (a taste
    # ending, a lazy lifecycle step), so it is not blamed on whoever's request
    # happened to trigger it.
    system = getattr(instance, "_audit_system", False)

    if old["plan_id"] != instance.plan_id:
        plan_model = sender._meta.get_field("plan").related_model
        before = plan_model._base_manager.filter(pk=old["plan_id"]).values_list("name", flat=True).first()
        record(AuditAction.PLAN_CHANGED, target=instance, system=system,
               summary=f"Plan changed from {before} to {instance.plan.name}",
               changes={"from": before, "to": instance.plan.name})

    if old["status"] != instance.status:
        record(AuditAction.SUBSCRIPTION_STATUS, target=instance, system=True,
               summary=f"Subscription {old['status']} -> {instance.status}",
               changes={"from": old["status"], "to": instance.status})


# =============================================================================
# Expense voids
# =============================================================================

@receiver(pre_save, sender="expenses.Expense")
@_safe
def capture_expense(sender, instance, **kwargs):
    old = _snapshot(sender, instance, "is_void")
    instance._audit_was_void = old["is_void"] if old else None


@receiver(post_save, sender="expenses.Expense")
@_safe
def on_expense_saved(sender, instance, created, **kwargs):
    # Only the False -> True transition is a void.
    if instance.is_void and getattr(instance, "_audit_was_void", None) is False:
        record(
            AuditAction.EXPENSE_VOIDED, actor=instance.voided_by, target=instance,
            summary=f"Expense of {instance.amount:,.2f} dated {instance.date} voided: {instance.void_reason}",
            changes={"amount": instance.amount, "date": instance.date, "reason": instance.void_reason},
        )


# =============================================================================
# Stock adjustments
# =============================================================================

@receiver(post_save, sender="sales.StockMovement")
@_safe
def on_stock_movement(sender, instance, created, **kwargs):
    if not created or instance.movement_type != "adjustment":
        return
    reason = instance.get_reason_display() or "no reason"
    record(
        AuditAction.STOCK_ADJUSTED, actor=instance.adjusted_by,
        organization=instance.organization_id, target=instance.product,
        summary=f"{instance.product.name}: {instance.quantity:+d} ({reason})",
        changes={"quantity": instance.quantity, "reason": instance.reason, "note": instance.reference},
    )
"""
Subscription rules (SRS SUB-01 to SUB-08). Views, middleware, signals, the payments app and the
billing job all go through here, so feature gating stays `has_feature("barcode")` and the
lifecycle exists in exactly one place.

Sections: lookup -> taste -> lifecycle -> limits -> pricing -> applying payments -> reminders.

Audit note: changes the PLATFORM makes (a taste ending, a lazy lifecycle step) set
`_audit_system = True` on the instance before saving, so core.audit_signals does not blame
whoever's request happened to trigger them.
"""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from . import conf
from .models import (
    Invoice, Payment, ReminderLog, Subscription, SubscriptionPlan, SubscriptionStatus,
)

logger = logging.getLogger(__name__)

# A Free plan never expires; a far-future end date keeps queries simple.
FAR_FUTURE = timedelta(days=36500)

S = SubscriptionStatus


# =============================================================================
# Lookup
# =============================================================================

def _free_plan():
    plan = SubscriptionPlan.objects.filter(slug="free").first()
    if plan is None:
        raise SubscriptionPlan.DoesNotExist(
            "No 'free' SubscriptionPlan exists - run `python manage.py seed_plans` first."
        )
    return plan


def owner_of(organization):
    """The active owner's User, or None."""
    membership = (
        organization.memberships.filter(role__slug="owner", is_active=True).select_related("user").first()
    )
    return membership.user if membership else None


def start_initial_subscription(organization):
    """
    Every new business starts on FREE (SUB-03). The taste starts later, on the first sale
    (SUB-04), unless TASTE_TRIGGER="signup".
    """
    subscription, _ = Subscription.objects.get_or_create(
        organization=organization,
        defaults={
            "plan": _free_plan(),
            "status": S.ACTIVE,
            "current_period_end": timezone.now() + FAR_FUTURE,
        },
    )
    if conf.taste_trigger() == "signup":
        start_taste(organization.pk)
    return subscription


start_trial = start_initial_subscription  # old name, kept for old imports


def get_subscription(organization):
    """Safe get-or-create (older orgs still get one), then advance the lifecycle."""
    subscription = getattr(organization, "subscription", None)
    if subscription is None:
        subscription = start_initial_subscription(organization)
    subscription.refresh_status()
    return subscription


def has_feature(organization, feature_name):
    return get_subscription(organization).has_feature(feature_name)


# =============================================================================
# Taste (SUB-04)
# =============================================================================

def start_taste(organization_id):
    """
    Start the one-time Business taste. Safe to call on every sale: a business that already used
    its taste (the common case) costs a single query. Returns the Subscription if a taste
    started, else None.
    """
    with transaction.atomic():
        sub = (
            Subscription.objects.select_for_update(of=("self",))
            .select_related("plan", "organization")
            .filter(organization_id=organization_id, taste_used=False)
            .first()
        )
        if sub is None or not sub.plan.is_free:
            return None
        plan = SubscriptionPlan.objects.filter(slug=conf.taste_plan_slug(), is_active=True).first()
        if plan is None:
            logger.warning("Taste plan %r not found; taste not started.", conf.taste_plan_slug())
            return None

        sub.plan = plan
        sub.status = S.TRIALING
        sub.taste_used = True
        sub.trial_end = timezone.now() + timedelta(days=conf.taste_days())
        sub.current_period_end = None
        sub.grace_end = None
        sub._audit_system = True            # the platform started it, not the cashier who made the sale
        sub.save(update_fields=[
            "plan", "status", "taste_used", "trial_end",
            "current_period_end", "grace_end", "updated_at",
        ])
    _notify(sub, "taste_started")
    return sub


# =============================================================================
# Lifecycle (SUB-01, SUB-08)
# =============================================================================

def _is_due(sub, now):
    """Cheap, query-free check so most requests never take a lock."""
    if sub.status == S.TRIALING:
        return bool(sub.trial_end and now >= sub.trial_end)
    if sub.status == S.ACTIVE:
        return bool(not sub.plan.is_free and sub.current_period_end and now >= sub.current_period_end)
    if sub.status == S.GRACE:
        return bool(sub.grace_end and now >= sub.grace_end)
    return False


def _end_taste(sub, now):
    """Taste over, unpaid: back to FREE if usage fits, otherwise read-only."""
    sub.plan = _free_plan()
    sub.grace_end = None
    if can_downgrade_to(sub.organization, sub.plan)[0]:
        sub.status = S.ACTIVE
        sub.current_period_end = now + FAR_FUTURE
        return "taste_ended_free"
    sub.status = S.RESTRICTED
    return "taste_ended_restricted"


def _advance(sub, now):
    """Apply ONE transition if due. Returns an event name or None."""
    if sub.status == S.TRIALING and sub.trial_end and now >= sub.trial_end:
        return _end_taste(sub, now)

    if (sub.status == S.ACTIVE and not sub.plan.is_free
            and sub.current_period_end and now >= sub.current_period_end):
        # Anchor grace to when the period ENDED, not to when someone next visited, so a quiet
        # account can't collect free time.
        sub.grace_end = sub.current_period_end + timedelta(days=conf.grace_days())
        sub.status = S.GRACE
        return "grace"

    if sub.status == S.GRACE and sub.grace_end and now >= sub.grace_end:
        sub.status = S.RESTRICTED
        return "restricted"
    return None


def refresh_subscription(subscription):
    """
    Advance the lifecycle if dates have passed. Locks the row so two requests can't both
    transition (and both notify). Returns True if anything changed.
    """
    now = timezone.now()
    if not _is_due(subscription, now):
        return False

    events = []
    with transaction.atomic():
        locked = (
            Subscription.objects.select_for_update(of=("self",))
            .select_related("plan", "organization").get(pk=subscription.pk)
        )
        for _ in range(4):                 # may chain: ACTIVE -> GRACE -> RESTRICTED
            event = _advance(locked, now)
            if event is None:
                break
            events.append(event)
        if events:
            locked._audit_system = True    # a date passing is the platform's doing, not the visitor's
            locked.save(update_fields=[
                "plan", "status", "grace_end", "current_period_end", "updated_at",
            ])

    for field in ("plan", "status", "grace_end", "current_period_end"):
        setattr(subscription, field, getattr(locked, field))
    if events:
        _notify(locked, events[-1])
    return bool(events)


def reactivate_if_within_limits(organization):
    """
    A read-only FREE business becomes active again once its usage fits the plan (SDD §5.6).
    Called from the subscription page and the daily job.
    """
    sub = get_subscription(organization)
    if sub.status == S.RESTRICTED and sub.plan.is_free and can_downgrade_to(organization, sub.plan)[0]:
        sub.status = S.ACTIVE
        sub.current_period_end = timezone.now() + FAR_FUTURE
        sub.save(update_fields=["status", "current_period_end", "updated_at"])
        return True
    return False


@transaction.atomic
def switch_to_free(organization):
    """Move to the Free plan. The caller checks can_downgrade_to() first."""
    sub = Subscription.objects.select_for_update(of=("self",)).get(pk=get_subscription(organization).pk)
    sub.plan = _free_plan()
    sub.status = S.ACTIVE
    sub.current_period_end = timezone.now() + FAR_FUTURE
    sub.grace_end = None
    sub.save(update_fields=["plan", "status", "current_period_end", "grace_end", "updated_at"])
    return sub


def _notify(subscription, event):
    """Tell the owner. Never raises: a notification must not break a request."""
    try:
        from core.notifications import notify_user

        owner = owner_of(subscription.organization)
        if owner is None:
            return
        org, plan = subscription.organization.name, subscription.plan.name
        grace = (
            f"{timezone.localtime(subscription.grace_end):%d %b}" if subscription.grace_end else ""
        )
        texts = {
            "taste_started": (
                "Your Business taste has started",
                f"You have {conf.taste_days()} days of the Business plan. Pay before it ends to keep it.",
                "info", "/subscriptions/upgrade/"),
            "taste_ended_free": (
                "Your Business taste has ended",
                f"{org} is now on the Free plan. Upgrade any time to get Business back.",
                "info", "/subscriptions/upgrade/"),
            "taste_ended_restricted": (
                "Your account is read-only",
                f"{org} is over the Free plan's limits. Reduce usage or upgrade to add records "
                f"again. Your data is safe.", "warning", "/subscriptions/upgrade/"),
            "grace": (
                "Your subscription needs renewing",
                f"{org}'s {plan} plan has ended. Renew by {grace} to keep adding records.",
                "warning", "/subscriptions/upgrade/"),
            "restricted": (
                "Account restricted",
                f"{org} is read-only. Renew to add sales, stock and staff again. "
                f"Your existing data is safe.", "danger", "/subscriptions/upgrade/"),
        }
        title, message, level, url = texts[event]
        notify_user(owner, title=title, message=message, level=level, url=url)
    except Exception:
        logger.exception("Could not send %s notification", event)


# =============================================================================
# Limits (SUB-03, ACCT-65)
# =============================================================================

# resource -> (plan field, label)
RESOURCES = {
    "users": ("max_users", "team members"),
    "products": ("max_products", "products"),
    "transactions": ("max_transactions_month", "sales this month"),
}


def usage_count(organization, resource, include_pending=True):
    """
    How much of a resource the business uses.

    For "users", PENDING invitations count as seats by default (include_pending=True), so an owner
    cannot issue more invitations than the plan allows. Downgrade and "over the limit" checks pass
    include_pending=False: an unused invitation is not a person, and accepting it re-checks the
    limit anyway.
    """
    if resource == "users":
        count = organization.memberships.filter(is_active=True).count()
        if include_pending:
            count += organization.invitations.pending().count()
        return count
    if resource == "products":
        return organization.products.count()
    if resource == "transactions":
        # Local month start (Africa/Blantyre), not UTC.
        first = timezone.localdate().replace(day=1)
        return organization.sales.filter(created_at__date__gte=first).count()
    raise ValueError(f"Unknown resource: {resource!r}")


def check_limit(organization, resource, adding=1):
    """
    May this business add `adding` more of `resource`? Returns (ok, message). Views call this
    BEFORE creating records and show the message as an upgrade prompt.
    """
    sub = get_subscription(organization)
    field, label = RESOURCES[resource]
    limit = sub.plan.get_limit(field)
    if limit is None:
        return True, ""
    if usage_count(organization, resource) + adding <= limit:
        return True, ""
    return False, f"Your {sub.plan.name} plan allows {limit} {label}. Upgrade your plan to add more."


def usage_summary(organization):
    """For the subscription page: [{resource, label, count, limit (None = unlimited), percent}]."""
    plan = get_subscription(organization).plan
    rows = []
    for resource, (field, label) in RESOURCES.items():
        limit, count = plan.get_limit(field), usage_count(organization, resource)
        percent = None if limit is None else min(int(count * 100 / limit), 100)
        rows.append({"resource": resource, "label": label, "count": count, "limit": limit, "percent": percent})
    return rows


def check_usage_limits(organization):
    """Limits currently EXCEEDED (field, label, count, limit). Pending invitations are not counted."""
    plan = get_subscription(organization).plan
    out = []
    for resource, (field, label) in RESOURCES.items():
        limit = plan.get_limit(field)
        count = usage_count(organization, resource, include_pending=False)
        if limit is not None and count > limit:
            out.append({"field": field, "label": label, "count": count, "limit": limit})
    return out


def can_downgrade_to(organization, new_plan):
    """(True, []) or (False, reasons). Never deletes anything: tells the owner what to reduce."""
    reasons = []
    for resource in ("users", "products"):
        field, label = RESOURCES[resource]
        limit = new_plan.get_limit(field)
        count = usage_count(organization, resource, include_pending=False)
        if limit is not None and count > limit:
            reasons.append(f"You have {count} {label} - {new_plan.name} allows {limit}.")
    return (not reasons, reasons)


# =============================================================================
# Pricing (SUB-05, SUB-06)
# =============================================================================

def first_month_offer_available(sub):
    """One per business, only while the taste is running, checked on the server."""
    return bool(
        sub.status == S.TRIALING and not sub.first_month_offer_used
        and sub.trial_end and timezone.now() < sub.trial_end
    )


def quote(subscription, plan, period="monthly"):
    """
    What to charge. The first-month discount applies to a MONTHLY purchase only; longer periods
    already carry their own prepay discount.
    """
    if period not in conf.PERIOD_DAYS:
        raise ValueError(f"Unknown billing period: {period!r}")
    if plan.is_free:
        raise ValueError("The Free plan has no checkout.")

    list_price = plan.price_for(period)
    amount, offer = list_price, False
    if period == "monthly" and first_month_offer_available(subscription):
        pct = conf.first_month_discount()
        amount = (list_price * (Decimal(100) - pct) / Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        offer = True
    return {"amount": amount, "list_price": list_price, "period": period, "first_month_offer": offer}


# =============================================================================
# Applying payments (SUB-02, SUB-06)
# =============================================================================

def _new_invoice_number(now):
    return f"INV-{now:%Y%m}-{get_random_string(6).upper()}"


def _apply_paid_period(sub, plan, *, amount, method, ref, period, offer):
    """
    Create the invoice + payment and EXTEND the subscription. `sub` is locked.

    Paying early on the SAME plan extends from the current period end, so no days are lost. A new
    plan, or an expired subscription, starts from now.
    """
    now = timezone.now()
    renewing_same_plan = (
        sub.plan_id == plan.pk and sub.status == S.ACTIVE
        and sub.current_period_end and sub.current_period_end > now
    )
    start = sub.current_period_end if renewing_same_plan else now
    end = start + timedelta(days=conf.PERIOD_DAYS[period])

    invoice = Invoice.objects.create(
        subscription=sub, invoice_number=_new_invoice_number(now), amount=amount,
        period_start=timezone.localtime(start).date(),
        period_end=timezone.localtime(end).date(), status="paid",
    )
    Payment.objects.create(
        invoice=invoice, amount=amount, payment_method=method,
        transaction_ref=ref, status="success",
    )

    sub.plan = plan
    sub.status = S.ACTIVE
    sub.billing_period = period
    sub.current_period_end = end
    sub.grace_end = None
    if offer:
        sub.first_month_offer_used = True
    sub.save(update_fields=[
        "plan", "status", "billing_period", "current_period_end",
        "grace_end", "first_month_offer_used", "updated_at",
    ])
    return invoice


@transaction.atomic
def apply_gateway_payment(subscription, plan, amount, provider_ref="", period="monthly", first_month_offer=False):
    """
    Called by payments.services.verify_and_apply() after the gateway confirmed the payment.
    Idempotent: the same provider_ref never creates a second invoice.

    Only the SUBSCRIPTION row is locked (of=("self",)). A plain select_for_update() would also lock
    the shared plan row and make every payment on the same plan queue behind each other.
    """
    if provider_ref:
        existing = Payment.objects.select_related("invoice").filter(transaction_ref=provider_ref).first()
        if existing:
            return existing.invoice

    sub = Subscription.objects.select_for_update(of=("self",)).select_related("plan").get(pk=subscription.pk)
    invoice = _apply_paid_period(
        sub, plan, amount=amount, method="paychangu", ref=provider_ref,
        period=period, offer=first_month_offer,
    )
    subscription.refresh_from_db()   # keep the caller's instance current
    return invoice


@transaction.atomic
def record_manual_payment(subscription, amount, payment_method, transaction_ref="", period="monthly"):
    """Staff/owner confirms a payment received outside the system."""
    sub = Subscription.objects.select_for_update(of=("self",)).select_related("plan").get(pk=subscription.pk)
    invoice = _apply_paid_period(
        sub, sub.plan, amount=amount, method=payment_method,
        ref=transaction_ref, period=period, offer=False,
    )
    subscription.refresh_from_db()
    return invoice


# =============================================================================
# Renewal reminders (SUB-07)
# =============================================================================

def reminder_kind(sub, today):
    """(kind, due_date) for the reminder due today, else (None, None). One kind per run."""
    if sub.plan.is_free or sub.status not in (S.ACTIVE, S.GRACE) or not sub.current_period_end:
        return None, None
    due = timezone.localtime(sub.current_period_end).date()
    left = (due - today).days
    kind = "d0" if left <= 0 else "d2" if left <= 2 else "d5" if left <= 5 else None
    return kind, due


def send_renewal_reminder(sub):
    """
    Email + in-app reminder with a link to renew. Sent once per (subscription, kind, due date).
    Paying moves the due date, so nothing is sent after payment. WhatsApp is added when templates
    are approved (NOT-02). Returns True if a reminder was sent.
    """
    kind, due = reminder_kind(sub, timezone.localdate())
    if kind is None:
        return False

    log, created = ReminderLog.objects.get_or_create(subscription=sub, kind=kind, due_date=due)
    if not created:
        return False

    owner = owner_of(sub.organization)
    if owner is None:
        log.delete()
        return False

    link = f"{settings.BASE_URL.rstrip('/')}{reverse('upgrade_plan')}"
    when = "today" if kind == "d0" else f"on {due:%d %b %Y}"
    subject = f"Your ChumaFlow {sub.plan.name} plan renews {when}"
    body = (
        f"Hello,\n\nYour {sub.plan.name} plan for {sub.organization.name} is due {when}.\n"
        f"Renew here: {link}\n\nYour records stay safe either way. Thank you for using ChumaFlow."
    )
    try:
        from django.core.mail import send_mail
        from core.notifications import notify_user

        send_mail(subject, body, None, [owner.email], fail_silently=False)
        notify_user(owner, title=subject, message="Tap to renew.", level="warning", url=reverse("upgrade_plan"))
    except Exception:
        log.delete()        # let the next run retry
        logger.exception("Reminder %s failed for subscription %s", kind, sub.pk)
        return False
    return True
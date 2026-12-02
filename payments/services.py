"""
Payment service: subscriptions call here, never the gateway directly
(subscriptions -> payments.services -> gateway adapter -> PayChangu).

verify_and_apply() is the ONLY place that turns "the gateway says it
succeeded" into "the subscription is extended". It locks the transaction row
for the whole verify-and-apply, so the callback and the webhook can fire at the
same moment and the payment is still applied exactly once (SDD §5.5).
"""
import logging
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.urls import reverse

from subscriptions.services import apply_gateway_payment, owner_of, quote

from .gateways.paychangu import PayChanguGateway
from .models import PaymentTransaction

logger = logging.getLogger(__name__)


def get_gateway():
    """One place to change which gateway is active."""
    return PayChanguGateway()


def _absolute(name):
    # BASE_URL is mandatory in production (settings.py), so links never
    # depend on the request's Host header.
    return f"{settings.BASE_URL.rstrip('/')}{reverse(name)}"


def start_subscription_checkout(subscription, plan, period="monthly"):
    """
    Create a pending transaction for the quoted price and return the hosted
    checkout URL. The amount comes from the SERVER (never the browser) and is
    whole kwacha, so what we store is exactly what PayChangu is asked to charge.
    """
    q = quote(subscription, plan, period)

    tx = PaymentTransaction.objects.create(
        subscription=subscription, plan=plan, amount=q["amount"], currency="MWK",
        billing_period=period, first_month_offer=q["first_month_offer"],
    )

    owner = owner_of(subscription.organization)
    if owner is None:
        raise ValueError("This business has no active owner to bill.")
    profile = getattr(owner, "profile", None)

    result = get_gateway().initiate_checkout(
        amount=q["amount"], currency="MWK", tx_ref=tx.tx_ref, email=owner.email,
        first_name=(profile.first_name if profile and profile.first_name else owner.username),
        last_name=(profile.last_name if profile else ""),
        callback_url=_absolute("payment_callback"),
        return_url=_absolute("payment_return"),
        title=f"{plan.name} plan - {subscription.organization.name}",
        description=f"{period.title()} subscription: {plan.name}",
        meta={"subscription_id": subscription.pk, "plan_id": plan.pk, "period": period},
    )
    return result["checkout_url"]


def _amount(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def verify_and_apply(tx_ref):
    """
    Returns the PaymentTransaction (status pending / success / failed), or None
    if the reference is unknown. Raises if the gateway can't be reached: the
    webhook then returns 5xx so PayChangu retries, and the callback tells the
    customer we are still confirming.

    The row lock is held during the gateway call (up to its 15 s timeout). That
    is deliberate: a second request waits, then sees applied=True and stops.
    """
    with transaction.atomic():
        tx = (
            PaymentTransaction.objects.select_for_update(of=("self",))
            .select_related("plan").filter(tx_ref=tx_ref).first()
        )
        if tx is None:
            logger.warning("verify_and_apply: unknown tx_ref %s", tx_ref)
            return None
        if tx.applied:
            return tx                              # webhook retry, or callback + webhook

        result = get_gateway().verify_transaction(tx_ref)
        tx.raw_verification = result["raw"]

        # Still being paid (customer on the hosted page, or mobile money pending):
        # not a failure. Leave it pending; the webhook will confirm.
        if result["status"] == "pending":
            tx.save(update_fields=["raw_verification", "updated_at"])
            return tx

        paid = _amount(result["amount"])
        ok = (
            result["status"] == "success"
            and result["tx_ref"] == tx.tx_ref
            and result["currency"] == tx.currency
            and paid is not None and paid >= tx.amount
        )
        if not ok:
            if result["status"] == "success":
                # Gateway says paid but reference/currency/amount don't match.
                logger.error("Payment %s verified as success but does not match: %s", tx_ref, result["raw"])
            tx.status = "failed"
            tx.save(update_fields=["status", "raw_verification", "updated_at"])
            return tx

        tx.status = "success"
        tx.applied = True
        tx.save(update_fields=["status", "applied", "raw_verification", "updated_at"])
        apply_gateway_payment(
            tx.subscription, tx.plan, tx.amount, provider_ref=tx.tx_ref,
            period=tx.billing_period, first_month_offer=tx.first_month_offer,
        )
        return tx
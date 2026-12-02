"""
Customer balance refresh and repayment allocation (SRS CRD-02, CRD-03).

Why a "replay" instead of incremental allocation
------------------------------------------------
The previous version allocated one payment at a time and was not
idempotent: running it twice for the same payment tried to create the
same (payment, sale) row again and crashed on the unique constraint.

This version recomputes the whole picture for a customer from source:

    1. The oldest debt is the OPENING balance, so repayments settle that first.
    2. What is left settles sales oldest-first (FIFO).
    3. Anything beyond that is customer credit (balance goes negative).

Because the result depends only on the data, running it 1 or 10 times
gives the same answer. It is also the repair path after any admin edit,
deleted payment or future void/return.

Everything here is safe to call inside another transaction (it uses
savepoints) and locks the customer row first.
"""
from collections import namedtuple
from decimal import Decimal

from django.db import transaction

from sales.models import Sale

from .models import Customer, Payment, PaymentAllocation

ZERO = Decimal("0.00")

# opening_open: part of the opening balance still unpaid.
# sales:        [(sale, open_amount), ...] for sales still unpaid, oldest first.
OpenItems = namedtuple("OpenItems", ["opening_open", "sales"])


def _replay(customer):
    """
    Pure computation (no writes). Returns
    (opening_open, open_left, allocations) where
      open_left   = [[sale, still_open_amount], ...] for ALL the customer's sales
      allocations = [(payment, sale, amount), ...] one tuple per payment/sale pair
    """
    org_id = customer.organization_id

    # Negative opening balance would be credit; it only matters to the
    # balance formula, never to allocation.
    opening_open = max(customer.opening_balance, ZERO)

    sales = (
        Sale.objects.filter(organization_id=org_id, customer=customer)
        .order_by("created_at", "id")
    )
    # What each sale still owes after the cash handed over at the till.
    open_left = [[s, max(s.total - s.amount_paid, ZERO)] for s in sales]

    payments = (
        Payment.objects.filter(organization_id=org_id, customer=customer)
        .order_by("created_at", "id")
    )

    allocations = []
    i = 0  # index of the oldest sale that may still be open
    for payment in payments:
        remaining = payment.amount

        # 1) Opening balance is the oldest debt.
        take = min(opening_open, remaining)
        opening_open -= take
        remaining -= take

        # 2) Then sales, oldest first.
        while remaining > 0 and i < len(open_left):
            sale, left = open_left[i]
            if left <= 0:
                i += 1
                continue
            take = min(left, remaining)
            allocations.append((payment, sale, take))
            open_left[i][1] = left - take
            remaining -= take
            if open_left[i][1] <= 0:
                i += 1
        # Anything still in `remaining` is credit; the balance formula
        # already accounts for it.

    return opening_open, open_left, allocations


def open_items(customer):
    """
    What the customer still owes, split into the opening balance and the
    unpaid sales (each with its open amount). Read-only. Used by the
    customer page and the ageing report so both show the same numbers.
    """
    opening_open, open_left, _ = _replay(customer)
    return OpenItems(
        opening_open=opening_open,
        sales=[(sale, left) for sale, left in open_left if left > 0],
    )


@transaction.atomic
def reallocate_customer(customer):
    """Rebuild every PaymentAllocation row for this customer. Returns the row count."""
    _, _, allocations = _replay(customer)

    PaymentAllocation.objects.filter(
        organization_id=customer.organization_id, payment__customer=customer,
    ).delete()
    PaymentAllocation.objects.bulk_create([
        PaymentAllocation(
            organization_id=customer.organization_id,
            payment=payment, sale=sale, amount=amount,
        )
        for payment, sale, amount in allocations
    ])
    return len(allocations)


@transaction.atomic
def refresh_customer(customer):
    """
    THE one entry point: lock the customer, rebuild allocations, recompute
    the cached balance. Accepts a Customer or a primary key. Idempotent.

    Views call this explicitly (so a failure rolls the action back loudly);
    signals call it as a safety net for admin and shell edits.
    """
    pk = getattr(customer, "pk", customer)
    locked = Customer.objects.select_for_update().get(pk=pk)
    reallocate_customer(locked)
    locked.update_balance()
    if isinstance(customer, Customer):
        customer.outstanding_balance = locked.outstanding_balance
    return locked


def allocate_payment(payment):
    """Backwards-compatible name for older imports. Now simply a full, safe rebuild."""
    return reallocate_customer(payment.customer)
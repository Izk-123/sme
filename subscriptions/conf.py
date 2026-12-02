"""
Subscription rules that must be settings, not constants in code
(SRS §5.3, SDD §5.6). Read at call time so tests and .env changes apply.
"""
from decimal import Decimal

from django.conf import settings

# Billing periods and how many days each one buys (SUB-06).
PERIOD_DAYS = {"monthly": 30, "quarterly": 90, "yearly": 365}
PERIOD_LABELS = {"monthly": "Monthly", "quarterly": "Quarterly", "yearly": "Yearly"}


def taste_days():
    return int(getattr(settings, "TASTE_DAYS", 7))


def grace_days():
    return int(getattr(settings, "GRACE_DAYS", 3))


def taste_trigger():
    """'first_sale' (default) or 'signup'."""
    return getattr(settings, "TASTE_TRIGGER", "first_sale")


def taste_plan_slug():
    return getattr(settings, "TASTE_PLAN_SLUG", "business")


def first_month_discount():
    return Decimal(str(getattr(settings, "FIRST_MONTH_DISCOUNT_PERCENT", 50)))
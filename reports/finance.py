"""
One definition of every money figure in the app.

The three rules:
  * P&L (accrual): revenue counts when a sale happens. Expenses count
    when incurred. COGS is the snapshotted SaleItem.unit_cost.
  * Cash (cash basis): counts only money that moved. Sale.amount_paid
    (cash at sale) + customer repayments on the way in; paid expenses +
    SupplierPayment.amount on the way out.
  * Everything is filtered by organization and by __date / __range so
    timezone handling is consistent across all reports.

Debt ageing does NOT do its own arithmetic. It asks
customers.services.open_items(), the same engine the customer page uses,
so the two screens can never disagree. That engine applies repayments to
the opening balance first, then to sales oldest-first.
"""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import (
    Count, DecimalField, ExpressionWrapper, F, Q, Sum,
)
from django.db.models.functions import Coalesce
from django.utils import timezone

from customers.models import Customer, Payment as CustomerPayment
from customers.services import open_items
from expenses.models import Expense
from sales.models import Product, Sale, SaleItem
from suppliers.models import Supplier, SupplierPayment

ZERO = Decimal("0.00")
MONEY = DecimalField(max_digits=14, decimal_places=2)

# COGS per unit: snapshotted cost, else the current product cost.
LINE_COST = Coalesce(
    F("unit_cost"),
    F("product__cost_price"),
    output_field=DecimalField(max_digits=12, decimal_places=2),
)

# Unpaid per sale: total - amount_paid.
UNPAID_PER_SALE = ExpressionWrapper(
    F("total") - F("amount_paid"), output_field=MONEY,
)

# A sale with no due_date is treated as due this many days after it was made.
DEFAULT_CREDIT_DAYS = 30


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------

def today():
    return timezone.localdate()


def month_bounds(year, month):
    return (
        date(year, month, 1),
        date(year, month, calendar.monthrange(year, month)[1]),
    )


def previous_month(year, month):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def pct_change(current, previous):
    """Percent change from `previous` to `current`, or None if previous == 0."""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def _sum(qs, field):
    return qs.aggregate(t=Sum(field))["t"] or ZERO


# ---------------------------------------------------------------------------
# The one money report
# ---------------------------------------------------------------------------

def period_figures(org, start, end):
    """
    Aggregate every money figure the reports need for a date range.

    Returns a dict with Decimal values (never None). Coalesce in the
    aggregates ensures an empty period returns zeros rather than a
    None that breaks arithmetic downstream.
    """
    sales = Sale.objects.filter(
        organization=org, created_at__date__range=(start, end),
    )
    items = SaleItem.objects.filter(
        sale__organization=org, sale__created_at__date__range=(start, end),
    )
    expenses = Expense.objects.filter(organization=org, date__range=(start, end))

    # Revenue is everything invoiced, credit or cash.
    revenue = _sum(sales, "total")

    # "Credit sales" = the portion NOT collected at the time of sale.
    # Summing (total - amount_paid) across every sale gives that figure
    # exactly: a fully-paid sale contributes 0; a fully-credit sale
    # contributes its total; a partial sale contributes its unpaid part.
    credit_sales = sales.aggregate(t=Sum(UNPAID_PER_SALE))["t"] or ZERO
    cash_sales = revenue - credit_sales

    cogs = items.aggregate(
        t=Sum(ExpressionWrapper(F("quantity") * LINE_COST, output_field=MONEY))
    )["t"] or ZERO

    unknown_cost_lines = items.filter(
        unit_cost__isnull=True, product__cost_price__isnull=True,
    ).count()

    total_expenses = _sum(expenses, "amount")
    unpaid_expenses = _sum(expenses.filter(on_credit=True), "amount")

    customer_payments = _sum(
        CustomerPayment.objects.filter(
            organization=org, created_at__date__range=(start, end),
        ), "amount",
    )
    supplier_payments = _sum(
        SupplierPayment.objects.filter(
            organization=org, date__range=(start, end),
        ), "amount",
    )

    gross_profit = revenue - cogs
    net_profit = gross_profit - total_expenses
    cash_in = cash_sales + customer_payments
    cash_out = (total_expenses - unpaid_expenses) + supplier_payments

    return {
        "revenue": revenue,
        "cogs": cogs,
        "gross_profit": gross_profit,
        "gross_margin": round(gross_profit / revenue * 100, 1) if revenue else None,
        "expenses": total_expenses,
        "net_profit": net_profit,
        "unknown_cost_lines": unknown_cost_lines,
        "credit_sales": credit_sales,
        "cash_sales": cash_sales,
        "customer_payments": customer_payments,
        "supplier_payments": supplier_payments,
        "paid_expenses": total_expenses - unpaid_expenses,
        "unpaid_expenses": unpaid_expenses,
        "cash_in": cash_in,
        "cash_out": cash_out,
        "net_cash": cash_in - cash_out,
    }


# ---------------------------------------------------------------------------
# Per-product / per-category breakdowns
# ---------------------------------------------------------------------------

def product_profit(org, start, end, limit=10):
    return (
        SaleItem.objects.filter(
            sale__organization=org, sale__created_at__date__range=(start, end),
        )
        .values("product__name")
        .annotate(
            qty=Sum("quantity"),
            revenue=Sum(ExpressionWrapper(
                F("quantity") * F("unit_price"), output_field=MONEY)),
            cost=Coalesce(
                Sum(ExpressionWrapper(F("quantity") * LINE_COST, output_field=MONEY)),
                ZERO, output_field=MONEY,
            ),
            unknown=Count("id", filter=Q(
                unit_cost__isnull=True, product__cost_price__isnull=True)),
        )
        .annotate(profit=ExpressionWrapper(
            F("revenue") - F("cost"), output_field=MONEY))
        .order_by("-profit")[:limit]
    )


def expenses_by_category(org, start, end):
    return (
        Expense.objects.filter(organization=org, date__range=(start, end))
        .values("category__name")
        .annotate(total=Sum("amount"))
        .order_by("-total")
    )


# ---------------------------------------------------------------------------
# Inventory valuation & debts
# ---------------------------------------------------------------------------

def stock_value_at_cost(org):
    """
    Total cost-basis value of on-hand inventory for an organization.

    Excludes non-stock services and products without a known `cost_price`,
    returning `Decimal("0.00")` when there is nothing to value.
    """
    line_value = ExpressionWrapper(
        F("stock_quantity") * F("cost_price"),
        output_field=MONEY,
    )
    total = (
        Product.objects
        .filter(
            organization=org,
            cost_price__isnull=False,
        )
        .exclude(product_type="service")
        .aggregate(t=Sum(line_value))["t"]
    )
    return total or ZERO


def receivables(org):
    qs = (
        Customer.objects
        .filter(organization=org, outstanding_balance__gt=0)
        .order_by("-outstanding_balance")
    )
    return qs, _sum(qs, "outstanding_balance")


def payables(org):
    qs = (
        Supplier.objects
        .filter(organization=org, outstanding_balance__gt=0)
        .order_by("-outstanding_balance")
    )
    return qs, _sum(qs, "outstanding_balance")


# ---------------------------------------------------------------------------
# Debt ageing
# ---------------------------------------------------------------------------

def _age_bucket(days_overdue):
    """Return one of 'current', '1_30', '31_60', '61_plus'."""
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1_30"
    if days_overdue <= 60:
        return "31_60"
    return "61_plus"


def _due_date(sale):
    """
    When a sale's unpaid part falls due: its own due_date if set, else
    DEFAULT_CREDIT_DAYS after the sale. The sale day is taken in the
    business's local time zone, not UTC, so a late-evening sale doesn't
    age from the wrong day.
    """
    if sale.due_date:
        return sale.due_date
    sold_on = timezone.localtime(sale.created_at).date()
    return sold_on + timedelta(days=DEFAULT_CREDIT_DAYS)


def debt_ageing(org):
    """
    Per-customer ageing of what they owe (SRS CRD-03).

    Uses customers.services.open_items(), the same engine as the customer
    detail page, so both screens show identical figures:

        1. Repayments settle the OPENING balance first (the oldest debt).
        2. What is left settles sales oldest-first.
        3. Each sale's still-open amount lands in an age bucket by how far
           past its due date it is.

    The opening balance has no sale date, so it is reported in its own
    column (`prior_or_opening`) rather than guessed into a bucket.

    Row keys (unchanged, so the template keeps working):
        customer, current, 1_30, 31_60, 61_plus, prior_or_opening, total_owed

    Customers are picked by the cached balance (indexed, cheap). If that
    cache ever drifts, run `manage.py recompute_balances --apply`.

    Cost: one open_items() call per owing customer (a few queries each).
    Fine at pilot scale; precompute in a nightly job if a business grows
    to thousands of debtors.
    """
    today_ = today()
    rows = []

    owing = Customer.objects.filter(
        organization=org, outstanding_balance__gt=0,
    )

    for customer in owing:
        items = open_items(customer)

        buckets = {"current": ZERO, "1_30": ZERO, "31_60": ZERO, "61_plus": ZERO}
        for sale, open_amount in items.sales:
            days_overdue = (today_ - _due_date(sale)).days
            buckets[_age_bucket(days_overdue)] += open_amount

        rows.append({
            "customer": customer,
            **buckets,
            "prior_or_opening": items.opening_open,
            "total_owed": sum(buckets.values(), ZERO) + items.opening_open,
        })

    rows.sort(key=lambda r: r["total_owed"], reverse=True)
    return rows
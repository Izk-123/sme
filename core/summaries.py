"""
Builds the end-of-day summary for ONE business (SRS NOT-03, ENG-02).

Pure read-only: every figure comes from reports.finance, so the message
always agrees with the dashboard and the reports (SDD §5.11). Plain
words, no accounting terms.

This module only COMPOSES the message. It does not decide who receives
it — that is the daily-summary job's job:

  * Recipients are users holding Perm.SUMMARY_RECEIVE, filtered by their
    per-user, per-business NotificationPreference flags
    (summary_in_app / summary_email).
  * The job uses had_recent_activity() to skip businesses that have been
    quiet for ACTIVITY_WINDOW_DAYS, and DailySummaryLog's unique
    (organization, recipient, summary_date) constraint to be safe to run
    twice (SDD §8.7).
"""
from dataclasses import dataclass
from datetime import date, timedelta

from django.conf import settings
from django.db.models import F
from django.urls import reverse

from expenses.models import Expense
from reports import finance
from sales.models import Product, Sale

# money._format is module-private but lives in this app; reusing it keeps
# one definition of how kwacha is written.
from .templatetags.money import SYMBOLS, _format

# A business with no sales or expenses for this many days is not nagged.
ACTIVITY_WINDOW_DAYS = 7


@dataclass(frozen=True)
class DailySummary:
    """Everything the daily-summary job needs to deliver one business's message."""

    title: str      # in-app notification title
    short: str      # in-app notification body (one line)
    subject: str    # email subject
    body: str       # email body (plain text, newline-delimited)


def had_recent_activity(org, day) -> bool:
    """
    True if the business recorded a sale or expense in the last
    ACTIVITY_WINDOW_DAYS days, including `day`.

    The daily job uses this to skip silent businesses so we don't send
    "0 sales today" emails into the void.
    """
    since = day - timedelta(days=ACTIVITY_WINDOW_DAYS - 1)
    return (
        Sale.objects.filter(
            organization=org, created_at__date__range=(since, day)
        ).exists()
        or Expense.objects.filter(
            organization=org, date__range=(since, day)
        ).exists()
    )


def build_daily_summary(org, day: date) -> DailySummary:
    """
    Compose the summary for `day` (a LOCAL business date, not UTC).

    Every number is pulled from reports.finance so the message can never
    disagree with the dashboard or the reports. No arithmetic happens
    here except the "up/down X% on yesterday" phrasing.
    """
    symbol = SYMBOLS.get(org.currency, org.currency)

    def m(amount):
        """Format an amount in the business's own currency."""
        return _format(amount, symbol, None)

    f = finance.period_figures(org, day, day)
    yesterday = day - timedelta(days=1)
    prev = finance.period_figures(org, yesterday, yesterday)

    sales_count = Sale.objects.filter(organization=org, created_at__date=day).count()

    owed_qs, owed_total = finance.receivables(org)
    owing_count = owed_qs.count()
    _, owe_total = finance.payables(org)

    low_stock = (
        Product.objects
        .filter(organization=org, stock_quantity__lte=F("low_stock_threshold"))
        .exclude(product_type="service")
        .count()
    )

    # ---- Sales line, with the change against yesterday ----
    change = finance.pct_change(f["revenue"], prev["revenue"])
    if change is None:
        trend = ""
    elif change >= 0:
        trend = f", up {change}% on yesterday"
    else:
        trend = f", down {abs(change)}% on yesterday"

    lines = [
        f"{org.name}: end-of-day summary for {day:%A %d %B %Y}",
        "",
        f"Sales today: {m(f['revenue'])} from {sales_count} sale(s){trend}",
        f"  Money taken at the till: {m(f['cash_sales'])}",
        f"  Sold on credit: {m(f['credit_sales'])}",
        f"Repayments received: {m(f['customer_payments'])}",
        f"Profit on goods sold: {m(f['gross_profit'])}",
        f"Expenses recorded: {m(f['expenses'])}",
        f"Profit after expenses: {m(f['net_profit'])}",
        "",
        f"Customers owe you: {m(owed_total)} ({owing_count} customer(s))",
        f"You owe suppliers: {m(owe_total)}",
        f"Low on stock: {low_stock} product(s)",
    ]

    # ---- Things that need the owner's attention ----
    attention = []
    if sales_count == 0:
        attention.append("No sales were recorded today.")
    if f["expenses"] == 0 and sales_count > 0:
        attention.append(
            "No expenses were recorded today. Add transport, airtime, rent or "
            "electricity so your profit is right."
        )
    if f["unknown_cost_lines"]:
        attention.append(
            f"{f['unknown_cost_lines']} item(s) sold today have no cost recorded, "
            "so the profit may look higher than it really is."
        )
    if low_stock:
        attention.append(f"{low_stock} product(s) are running low. Check your stock.")
    if attention:
        lines += ["", "Needs your attention:"] + [f"- {a}" for a in attention]

    # ---- Deep links. The notification-preferences screen lives in
    #      accounts now; its URL name is `settings` and the notifications
    #      section is the `#notifications` anchor on that page.
    base = settings.BASE_URL.rstrip("/")
    lines += [
        "",
        f"Open ChumaFlow: {base}{reverse('home')}",
        f"Change or stop these summaries: {base}{reverse('settings')}#notifications",
    ]

    return DailySummary(
        title=f"Today: {m(f['revenue'])} in sales",
        short=(
            f"{sales_count} sale(s). Profit after expenses {m(f['net_profit'])}. "
            f"Customers owe you {m(owed_total)}."
        ),
        subject=f"ChumaFlow daily summary: {org.name}, {day:%d %b}",
        body="\n".join(lines),
    )
"""
Core views: dashboard, menus, first-login guidance, onboarding wizard, activity
log, notification settings and the public landing page.

Design notes
------------
- One source of truth for money: KPIs delegate to reports.finance.
- One source of truth for access: core.permissions. Navigation links and the
  financial cards are derived from the permission map, never from role lists.
- Onboarding is owner-only (org.configure), validates the step, redirects after
  every POST (post/redirect/get), and checks plan limits before inviting staff.
"""
import re
from datetime import datetime, timedelta

from django.conf import settings as dj_settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.db.models import F, Q, Sum
from django.db.models.functions import TruncDate
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import ListView, TemplateView, UpdateView, View

from accounts.models import Invitation, Role, UserPreference
from customers.models import Customer
from organizations.models import Organization
from reports import finance
from sales.models import Product, Sale, SaleItem
from subscriptions.models import SubscriptionPlan
from subscriptions.services import check_limit

from .forms import NotificationSettingsForm
from .getting_started import build_checklist
from .models import AuditAction, AuditLog, NotificationSetting
from .permissions import (
    OrganizationMixin,
    Perm,
    PermissionRequiredMixin,
    request_permissions,
)

User = get_user_model()


# =============================================================================
# Constants & helpers
# =============================================================================

# (url name, label, permission). The dashboard shows an item only if the user's
# role holds the permission, so adding a role or permission never touches this list.
NAV_ITEMS = [
    ("record_sale", "Record Sale", Perm.SALES_RECORD),
    ("receive_stock", "Receive Stock", Perm.INVENTORY_RECEIVE),
    ("stock_adjustment_create", "Adjust Stock", Perm.INVENTORY_ADJUST),
    ("stock_valuation", "Stock Valuation", Perm.INVENTORY_VIEW),
    ("product_import", "Import Products", Perm.INVENTORY_IMPORT),
    ("product_export", "Export Products", Perm.INVENTORY_EXPORT),
    ("expense_list", "Expenses", Perm.EXPENSES_VIEW),
    ("profit_loss", "Profit & Loss", Perm.REPORTS_VIEW),
    ("sales_report", "Sales Report", Perm.REPORTS_VIEW),
    ("expense_trends", "Expense Trends", Perm.REPORTS_VIEW),
    ("report_debt_ageing", "Who Owes Me", Perm.REPORTS_VIEW),
    ("supplier_list", "Suppliers", Perm.SUPPLIERS_VIEW),
    ("customer_list", "Customers", Perm.CUSTOMERS_VIEW),
    ("customer_add", "Add Customer", Perm.CUSTOMERS_ADD),
    ("team_list", "Manage Team", Perm.TEAM_MANAGE),
    ("subscription_detail", "Subscription", Perm.BILLING_MANAGE),
    ("audit_log", "Activity Log", Perm.AUDIT_VIEW),
]

LANDING_STATS_CACHE_KEY = "landing_stats"
LANDING_STATS_TIMEOUT = 600  # 10 minutes
MAX_ONBOARDING_STEP = 6
MODULE_SLUG = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
MAX_MODULES = 30


def links_for(permissions) -> list[tuple[str, str]]:
    """Navigation links (url name, label) the given permissions allow."""
    return [(name, label) for name, label, perm in NAV_ITEMS if perm in permissions]


def _get_role_slug(membership) -> str | None:
    if membership and membership.role_id:
        return membership.role.slug
    return None


def _parse_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _clean_phone(raw: str) -> str:
    """Trim to the column size and normalise like Organization.clean() does."""
    raw = (raw or "").strip()[:20]
    if not raw:
        return ""
    try:
        from accounts.verification import normalize_malawi_phone
    except ImportError:
        return raw
    return normalize_malawi_phone(raw) or raw


def _build_sales_trend(org, end_date, days: int = 7) -> list[float]:
    """Daily sales totals for the last `days` days ending on `end_date`, as floats (one query)."""
    start = end_date - timedelta(days=days - 1)
    rows = (
        Sale.objects
        .filter(organization=org, created_at__date__range=(start, end_date))
        .annotate(day=TruncDate("created_at"))     # local day (Africa/Blantyre)
        .values("day")
        .annotate(day_total=Sum("total"))          # not "total": that would clash with the field
        .order_by()
    )
    by_day = {r["day"]: r["day_total"] for r in rows}
    return [float(by_day.get(start + timedelta(days=i)) or 0) for i in range(days)]


def _build_stock_health(org, limit: int = 5) -> tuple[list[dict], int]:
    """
    Build dynamic stock health items for the dashboard card.

    Uses `low_stock_threshold` as the reference baseline (treating 2.5x the
    threshold as a full 100% shelf bar) and classifies each product as
    `low`, `medium`, or `healthy`.
    """
    products = (
        Product.objects
        .filter(organization=org)
        .exclude(product_type="service")
        .select_related("unit")
        .order_by("stock_quantity", "name")[:limit]
    )

    items: list[dict] = []
    percentages: list[int] = []

    for product in products:
        qty = max(int(product.stock_quantity or 0), 0)
        threshold = max(int(product.low_stock_threshold or 0), 1)
        full_shelf_qty = threshold * 2.5
        pct = round(min(100, max(0, (qty / full_shelf_qty) * 100)))

        if qty <= (product.low_stock_threshold or 0):
            state = "low"
        elif pct < 55:
            state = "medium"
        else:
            state = "healthy"

        unit_label = product.unit.symbol if product.unit else "units"
        items.append({
            "id": product.pk,
            "name": product.name,
            "qty": qty,
            "unit": unit_label,
            "pct": pct,
            "state": state,
        })
        percentages.append(pct)

    avg_pct = round(sum(percentages) / len(percentages)) if percentages else 100
    return items, avg_pct


# =============================================================================
# Dashboard & live KPIs
# =============================================================================

class DashboardView(LoginRequiredMixin, TemplateView):
    """Main overview for the user's active business."""

    template_name = "core/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        request = self.request
        org = request.organization
        role = _get_role_slug(request.membership)
        perms = request_permissions(request)
        show_financials = Perm.FINANCE_VIEW in perms

        # Superusers / accounts without a business: clean view, no onboarding flags burned.
        if not org:
            context.update({
                "links": links_for(perms),
                "role": role,
                "products_missing_cost": 0,
                "show_financials": False,
                "show_welcome": False,
                "stock_health": [],
                "avg_stock_health": 100,
            })
            return context

        today = timezone.localdate()
        yesterday = today - timedelta(days=1)

        today_figures = finance.period_figures(org, today, today)
        # Yesterday does not change during the day: cache it for 5 minutes.
        yesterday_figures = cache.get_or_set(
            f"dash:yday:{org.pk}:{yesterday}",
            lambda: finance.period_figures(org, yesterday, yesterday),
            300,
        )
        today_sales = today_figures["revenue"]
        sales_change = finance.pct_change(today_sales, yesterday_figures["revenue"])

        products_missing_cost = (
            Product.objects.filter(organization=org)
            .exclude(product_type="service")
            .filter(Q(cost_price__isnull=True) | Q(cost_price=0))
            .count()
        )
        customer_count = Customer.objects.filter(organization=org).count()

        top_products = (
            SaleItem.objects.filter(sale__organization=org)
            .values("product__name")
            .annotate(
                total_quantity=Sum("quantity"),
                total_revenue=Sum(F("quantity") * F("unit_price")),
            )
            .order_by("-total_revenue")[:5]
        )
        low_stock_products = (
            Product.objects
            .filter(organization=org, stock_quantity__lte=F("low_stock_threshold"))
            .exclude(product_type="service")
            .order_by("stock_quantity")[:5]
        )
        recent_sales = (
            Sale.objects.filter(organization=org)
            .select_related("customer")
            .order_by("-created_at")[:5]
        )
        stock_health, avg_stock_health = _build_stock_health(org, limit=5)

        # First-login welcome modal and the owner's getting-started checklist.
        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        context["show_welcome"] = not pref.tour_seen

        if role == "owner" and not pref.getting_started_dismissed:
            checklist = build_checklist(org)
            if not checklist["all_done"]:
                context["checklist"] = checklist

        context.update({
            "today_sales": today_sales,
            "sales_change": sales_change,
            "sales_trend": _build_sales_trend(org, today, days=7),
            "top_products": top_products,
            "low_stock_products": low_stock_products,
            "recent_sales": recent_sales,
            "stock_health": stock_health,
            "avg_stock_health": avg_stock_health,
            "customer_count": customer_count,
            "products_missing_cost": products_missing_cost,
            "links": links_for(perms),
            "role": role,
            "show_financials": show_financials,
        })

        # Sensitive keys are only present for roles that hold finance.view.
        if show_financials:
            context.update({
                "today_expenses": today_figures["expenses"],
                "gross_profit": today_figures["gross_profit"],
                "net_profit": today_figures["net_profit"],
                "stock_value": finance.stock_value_at_cost(org),
                "customers_owing": (
                    Customer.objects.filter(organization=org, outstanding_balance__gt=0)
                    .order_by("-outstanding_balance")[:5]
                ),
            })
        return context


class DashboardKPIPartialView(LoginRequiredMixin, TemplateView):
    """HTMX fragment with only the top KPI cards (live polling)."""

    template_name = "core/_kpi_cards.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.request.organization
        show_financials = Perm.FINANCE_VIEW in request_permissions(self.request)

        if not org:
            context.update({
                "today_sales": 0, "today_expenses": 0, "gross_profit": 0,
                "net_profit": 0, "stock_value": 0, "show_financials": False,
            })
            return context

        today = timezone.localdate()
        figures = finance.period_figures(org, today, today)
        context.update({"today_sales": figures["revenue"], "show_financials": show_financials})
        if show_financials:
            context.update({
                "today_expenses": figures["expenses"],
                "gross_profit": figures["gross_profit"],
                "net_profit": figures["net_profit"],
                "stock_value": finance.stock_value_at_cost(org),
            })
        return context


# =============================================================================
# Navigation menus & first-login guidance
# =============================================================================

class ActionMenuView(LoginRequiredMixin, TemplateView):
    template_name = "core/action_menu.html"


class MoreMenuView(LoginRequiredMixin, TemplateView):
    template_name = "core/more_menu.html"


class GetStartedActionView(LoginRequiredMixin, View):
    """POST: update the guidance flags. 204 for fetch(), redirect for forms."""

    ACTIONS = {
        "tour-seen": {"tour_seen": True},
        "dismiss": {"getting_started_dismissed": True},
        "restart": {"tour_seen": False, "getting_started_dismissed": False},
    }

    def post(self, request, action: str):
        changes = self.ACTIONS.get(action)
        if changes is None:
            raise Http404

        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        for field_name, value in changes.items():
            setattr(pref, field_name, value)
        pref.save(update_fields=list(changes))

        if request.headers.get("X-Requested-With") == "fetch":
            return HttpResponse(status=204)
        return redirect("home")


# =============================================================================
# Activity log (ADM-03) and notification settings (ENG-09)
# =============================================================================

class AuditLogListView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, ListView):
    """
    The business's activity log, newest first. Filters: ?action=, ?user=<id>,
    ?from=YYYY-MM-DD, ?to=YYYY-MM-DD, ?q=text. Read-only.
    """

    required_permission = Perm.AUDIT_VIEW
    template_name = "core/audit_log.html"
    context_object_name = "entries"
    paginate_by = 50

    def get_queryset(self):
        get = self.request.GET
        qs = (
            AuditLog.objects
            .filter(organization=self.get_organization())
            .select_related("actor")
        )
        if get.get("action") in AuditAction.values:
            qs = qs.filter(action=get["action"])
        if (get.get("user") or "").isdigit():
            qs = qs.filter(actor_id=get["user"])

        start, end = _parse_date(get.get("from")), _parse_date(get.get("to"))
        if start:
            qs = qs.filter(created_at__date__gte=start)
        if end:
            qs = qs.filter(created_at__date__lte=end)

        q = (get.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(summary__icontains=q) | Q(actor_label__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        get = self.request.GET
        context["actions"] = AuditAction.choices
        context["members"] = (
            User.objects.filter(memberships__organization=self.get_organization()).distinct()
        )
        context["filters"] = {k: get.get(k, "") for k in ("action", "user", "from", "to", "q")}
        return context


class NotificationSettingsView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, UpdateView):
    """The user's own notification choices for this business. Works in read-only mode too."""

    required_permission = Perm.NOTIFICATIONS_MANAGE
    form_class = NotificationSettingsForm
    template_name = "core/notification_settings.html"
    success_url = reverse_lazy("notification_settings")

    def get_object(self, queryset=None):
        return NotificationSetting.for_user(self.request.user, self.get_organization())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        subscription = getattr(self.request, "subscription", None)
        # Email summaries are a paid-plan channel; the template can say so.
        context["email_available"] = bool(subscription and not subscription.plan.is_free)
        return context

    def form_valid(self, form):
        messages.success(self.request, "Notification settings saved.")
        return super().form_valid(form)


# =============================================================================
# Onboarding wizard (6 steps), owner only
# =============================================================================

class OnboardingWizardView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, TemplateView):
    """Entry point for the wizard. It changes business settings, so it is owner-only."""

    required_permission = Perm.ORG_CONFIGURE
    template_name = "core/onboarding/wizard.html"

    def get(self, request, *args, **kwargs):
        if request.organization.onboarding_completed:
            return redirect("home")
        return super().get(request, *args, **kwargs)


class OnboardingStepView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, View):
    """
    Steps: 1 business type, 2 size, 3 modules, 4 optional team invite,
    5 location and currency, 6 completion.

    POST always redirects to the next step, so a refresh cannot resubmit a form
    or create a second invitation. Intentionally has no write-lock mixin, so a
    read-only business can still finish setup.
    """

    required_permission = Perm.ORG_CONFIGURE

    @staticmethod
    def _valid(step: int) -> None:
        if not 1 <= step <= MAX_ONBOARDING_STEP:
            raise Http404

    def get(self, request, step: int):
        self._valid(step)
        if request.organization.onboarding_completed:
            return redirect("home")

        context = {}
        if step == MAX_ONBOARDING_STEP:
            # Pop once so a reload doesn't show the one-time invite link again.
            context["invite_link"] = request.session.pop("onboarding_invite_link", None)
        return render(request, f"core/onboarding/step_{step}.html", context)

    def post(self, request, step: int):
        self._valid(step)
        org = request.organization
        if org.onboarding_completed:
            return redirect("home")

        if step == 1:
            business_type = request.POST.get("business_type")
            if business_type in dict(org.BUSINESS_TYPES):
                org.business_type = business_type
                org.save(update_fields=["business_type"])

        elif step == 2:
            business_size = request.POST.get("business_size")
            if business_size in dict(org.SIZE_CHOICES):
                org.business_size = business_size
                org.save(update_fields=["business_size"])

        elif step == 3:
            # Well-formed slugs only, capped, de-duplicated, order kept.
            picked = [m for m in request.POST.getlist("modules") if MODULE_SLUG.match(m)]
            org.enabled_modules = list(dict.fromkeys(picked))[:MAX_MODULES]
            org.save(update_fields=["enabled_modules"])

        elif step == 4:
            self._handle_optional_invite(request, org)

        elif step == 5:
            org.address = request.POST.get("address", "").strip()[:255]
            org.city = request.POST.get("city", "").strip()[:100]
            org.phone_number = _clean_phone(request.POST.get("phone_number"))
            currency = request.POST.get("currency")
            if currency in dict(org.CURRENCY_CHOICES):
                org.currency = currency
            org.save(update_fields=["address", "city", "phone_number", "currency"])

        elif step == MAX_ONBOARDING_STEP:
            org.onboarding_completed = True
            org.save(update_fields=["onboarding_completed"])
            return redirect("home")

        next_step = step + 1
        if next_step > MAX_ONBOARDING_STEP:
            return redirect("home")
        return redirect("onboarding_step", step=next_step)

    @staticmethod
    def _handle_optional_invite(request, org) -> None:
        """Create a staff invitation if name and role are given and the plan allows another user."""
        full_name = request.POST.get("full_name", "").strip()[:200]
        role_slug = request.POST.get("role", "").strip()
        if not (full_name and role_slug):
            return

        ok, message = check_limit(org, "users")
        if not ok:
            messages.warning(request, message)
            return

        role = (
            Role.objects
            .filter(Q(organization__isnull=True) | Q(organization=org), slug=role_slug)
            .exclude(slug="owner")
            .first()
        )
        if not role:
            return

        invitation = Invitation.objects.create(
            organization=org, role=role, invited_by=request.user, full_name=full_name,
            phone_number=_clean_phone(request.POST.get("phone_number")),
        )
        base_url = getattr(dj_settings, "BASE_URL", "").rstrip("/")
        invite_path = reverse("accept_invitation", kwargs={"token": invitation.token})
        request.session["onboarding_invite_link"] = f"{base_url}{invite_path}"


# =============================================================================
# Public landing page
# =============================================================================

class LandingPageView(TemplateView):
    """Public marketing page. Signed-in users go straight to the dashboard."""

    template_name = "landing.html"

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("home")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["plans"] = (
            SubscriptionPlan.objects.filter(is_active=True).order_by("sort_order", "price_monthly")
        )
        context.update(cache.get_or_set(
            LANDING_STATS_CACHE_KEY, self._compute_stats, timeout=LANDING_STATS_TIMEOUT,
        ))
        return context

    @staticmethod
    def _compute_stats() -> dict[str, int]:
        return {
            "business_count": Organization.objects.count(),
            "product_count": Product.objects.count(),
            "transaction_count": Sale.objects.count(),
        }
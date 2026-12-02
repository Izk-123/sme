"""
Owner-only subscription views.

Design notes
------------
- Free plans and eligible downgrades switch immediately; paid plans and
  renewals start checkout in the `payments` app and only activate after
  payment verification succeeds.
- `UpgradePlanView` pre-builds `period_options` (`(code, label, price)`) per
  plan so templates never need dynamic dictionary-key lookups.
"""
import logging

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.permissions import OrganizationMixin, RoleRequiredMixin

from . import conf
from .models import SubscriptionPlan
from .services import (
    can_downgrade_to,
    first_month_offer_available,
    get_subscription,
    quote,
    reactivate_if_within_limits,
    switch_to_free,
    usage_summary,
)

logger = logging.getLogger(__name__)


class SubscriptionMixin(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin):
    """Base mixin enforcing authenticated owner access for subscription actions."""

    allowed_roles = ["owner"]


class PlansView(SubscriptionMixin, TemplateView):
    """Displays active plans alongside the organization's current subscription."""

    template_name = "subscriptions/plans.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["plans"] = SubscriptionPlan.objects.filter(is_active=True)
        context["subscription"] = get_subscription(self.get_organization())
        return context


class SubscriptionDetailView(SubscriptionMixin, TemplateView):
    """Shows current plan status, quota usage, first-month offer, and invoices."""

    template_name = "subscriptions/detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        organization = self.get_organization()

        # Automatically restore write access if a read-only Free org reduced usage.
        if reactivate_if_within_limits(organization):
            messages.success(
                self.request,
                "You're back within the Free plan's limits. Welcome back!",
            )

        subscription = get_subscription(organization)
        context["subscription"] = subscription
        context["usage"] = usage_summary(organization)  # [{label, count, limit, percent}]
        context["offer_available"] = first_month_offer_available(subscription)
        context["invoices"] = subscription.invoices.all()[:10]
        return context


class UpgradePlanView(SubscriptionMixin, View):
    """Handles plan upgrades, downgrades, renewals, and checkout initiation."""

    template_name = "subscriptions/upgrade.html"

    @staticmethod
    def _build_plan_cards(current_subscription) -> list[dict]:
        """
        Build template-ready card data for every active plan.

        Includes the current plan so owners can renew it directly, and attaches
        pre-paired `(code, label, price)` tuples for paid billing periods.
        """
        offer_eligible = first_month_offer_available(current_subscription)
        cards = []

        for plan in SubscriptionPlan.objects.filter(is_active=True):
            prices = None
            period_options = []
            offer_price = None

            if not plan.is_free:
                prices = {period: plan.price_for(period) for period in conf.PERIOD_DAYS}
                period_options = [
                    (code, label, prices[code])
                    for code, label in conf.PERIOD_LABELS.items()
                    if code in prices
                ]
                if offer_eligible:
                    offer_price = quote(current_subscription, plan, "monthly")["amount"]

            cards.append({
                "plan": plan,
                "is_current": plan.pk == current_subscription.plan_id,
                "prices": prices,
                "period_options": period_options,
                "offer_price": offer_price,
            })

        return cards

    def get(self, request):
        organization = self.get_organization()
        current = get_subscription(organization)

        return render(request, self.template_name, {
            "current_subscription": current,
            "cards": self._build_plan_cards(current),
            "periods": conf.PERIOD_LABELS,
            "offer_available": first_month_offer_available(current),
        })

    def post(self, request):
        organization = self.get_organization()
        current = get_subscription(organization)
        new_plan = get_object_or_404(
            SubscriptionPlan,
            pk=request.POST.get("plan"),
            is_active=True,
        )
        period = request.POST.get("period", "monthly")

        if period not in conf.PERIOD_DAYS:
            messages.error(request, "Choose a billing period.")
            return redirect("upgrade_plan")

        # Enforce quota checks before allowing a downgrade to a lower-priced tier.
        if new_plan.price_monthly < current.plan.price_monthly:
            allowed, reasons = can_downgrade_to(organization, new_plan)
            if not allowed:
                for reason in reasons:
                    messages.error(request, reason)
                messages.error(
                    request,
                    f"Reduce usage below {new_plan.name}'s limits before downgrading.",
                )
                return redirect("upgrade_plan")

        # Free plans switch immediately without going through payment checkout.
        if new_plan.is_free:
            switch_to_free(organization)
            messages.success(request, f"Switched to the {new_plan.name} plan.")
            return redirect("subscription_detail")

        # Paid plans/renewals start checkout; activation happens only after verification.
        from payments.services import start_subscription_checkout  # lazy import to avoid cycle

        try:
            checkout_url = start_subscription_checkout(current, new_plan, period)
        except Exception:
            logger.exception(
                "Could not start checkout for organization %s",
                organization.pk,
            )
            messages.error(
                request,
                "Couldn't start checkout right now. Please try again shortly.",
            )
            return redirect("upgrade_plan")

        return redirect(checkout_url)
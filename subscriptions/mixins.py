"""
PlanLimitMixin (SUB-03): blocks the add-form and its POST when the plan's
limit is reached, with an upgrade prompt.

Put it AFTER the login/role/subscription mixins so those run first:

    class ProductCreateView(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin,
                            SubscriptionWriteRequiredMixin, PlanLimitMixin, CreateView):
        limit_resource = "products"      # "products" | "users" | "transactions"
"""
from django.contrib import messages
from django.shortcuts import redirect

from .services import check_limit


class PlanLimitMixin:
    limit_resource = None
    limit_redirect = "upgrade_plan"

    def dispatch(self, request, *args, **kwargs):
        organization = getattr(request, "organization", None)
        if self.limit_resource and organization is not None and request.user.is_authenticated:
            ok, message = check_limit(organization, self.limit_resource)
            if not ok:
                messages.warning(request, message)
                return redirect(self.limit_redirect)
        return super().dispatch(request, *args, **kwargs)
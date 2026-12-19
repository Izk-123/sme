"""
Access control (SRS ACC-06, ACCT-64): ONE named-permission map instead of per-view role lists.

  * Permissions are named "area.action" (e.g. "sales.record") and listed in Perm / CATALOGUE.
  * ROLE_PERMISSIONS says what each role may do. It is the ONLY place roles are defined. Owners
    get everything, including permissions added later.
  * A view declares what it needs:

        class RecordSaleView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, TemplateView):
            required_permission = Perm.SALES_RECORD        # a tuple means "any of these"

  * Templates: {% if "sales.record" in role_perms %} (see context_processors.permissions_processor).
  * A role slug that is not in the map (e.g. a custom business role) has NO permissions: deny
    by default. Add it to ROLE_PERMISSIONS to grant access.
  * A typo in required_permission raises ImproperlyConfigured instead of silently locking
    everyone out.

RoleRequiredMixin (allowed_roles) still works so views can be migrated one at a time. New code
should use PermissionRequiredMixin.

Every redirect is HTMX-aware: for an HTMX request we answer HX-Redirect so the browser navigates
instead of swapping a whole page into a small target.
"""
import logging

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse
from django.shortcuts import redirect, resolve_url

logger = logging.getLogger("core.security")

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


# =============================================================================
# 1. The permission catalogue
# =============================================================================

class Perm:
    """Permission names. Use these constants in views so a typo fails at import."""

    SALES_VIEW = "sales.view"
    SALES_RECORD = "sales.record"

    INVENTORY_VIEW = "inventory.view"          # list, valuation, adjustment history
    INVENTORY_MANAGE = "inventory.manage"      # add/edit products, labels, barcode lookup
    INVENTORY_RECEIVE = "inventory.receive"
    INVENTORY_ADJUST = "inventory.adjust"
    INVENTORY_IMPORT = "inventory.import"
    INVENTORY_EXPORT = "inventory.export"

    CUSTOMERS_VIEW = "customers.view"
    CUSTOMERS_ADD = "customers.add"
    CUSTOMERS_EDIT = "customers.edit"          # edit, deactivate/reactivate
    CUSTOMERS_COLLECT = "customers.collect"    # record a repayment

    SUPPLIERS_VIEW = "suppliers.view"
    SUPPLIERS_MANAGE = "suppliers.manage"
    SUPPLIERS_PAY = "suppliers.pay"

    EXPENSES_VIEW = "expenses.view"
    EXPENSES_RECORD = "expenses.record"
    EXPENSES_VOID = "expenses.void"

    REPORTS_VIEW = "reports.view"
    REPORTS_EXPORT = "reports.export"
    REPORTS_INVENTORY = "reports.inventory"

    FINANCE_VIEW = "finance.view"              # profit, expenses, debts and stock value on the dashboard
    BILLING_MANAGE = "billing.manage"
    TEAM_MANAGE = "team.manage"
    ORG_CONFIGURE = "org.configure"            # onboarding wizard and business settings
    AUDIT_VIEW = "audit.view"
    SUMMARY_RECEIVE = "summary.receive"        # gets the daily summary (NOT-03)
    DATA_EXPORT_ALL = "data.export_all"        # download all business data (ACCT-92)

    SELF_SERVICE_USE = "selfservice.use"       # My work: own tasks, claims, requests, attendance (ACCT-70..72)
    SELF_SERVICE_REVIEW = "selfservice.review" # approve or reject staff claims and requests (ACCT-73)
    TASKS_ASSIGN = "tasks.assign"
    ATTENDANCE_MANAGE = "attendance.manage"


CATALOGUE = {
    Perm.SALES_VIEW: "See the list of sales.",
    Perm.SALES_RECORD: "Record a sale.",
    Perm.INVENTORY_VIEW: "See stock, stock value and adjustment history.",
    Perm.INVENTORY_MANAGE: "Add and edit products, print labels.",
    Perm.INVENTORY_RECEIVE: "Receive stock from suppliers.",
    Perm.INVENTORY_ADJUST: "Adjust stock (damaged, expired, count, theft).",
    Perm.INVENTORY_IMPORT: "Import products from a CSV file.",
    Perm.INVENTORY_EXPORT: "Export the product list.",
    Perm.CUSTOMERS_VIEW: "See customers, balances and history.",
    Perm.CUSTOMERS_ADD: "Add a customer.",
    Perm.CUSTOMERS_EDIT: "Edit, deactivate or reactivate a customer.",
    Perm.CUSTOMERS_COLLECT: "Record a repayment from a customer.",
    Perm.SUPPLIERS_VIEW: "See suppliers, balances and history.",
    Perm.SUPPLIERS_MANAGE: "Add and edit suppliers.",
    Perm.SUPPLIERS_PAY: "Record a payment to a supplier.",
    Perm.EXPENSES_VIEW: "See expenses.",
    Perm.EXPENSES_RECORD: "Record and edit expenses.",
    Perm.EXPENSES_VOID: "Void an expense.",
    Perm.REPORTS_VIEW: "Open profit, cash, sales and debt reports.",
    Perm.REPORTS_EXPORT: "Download reports as PDF or Excel.",
    Perm.REPORTS_INVENTORY: "Open the stock report.",
    Perm.FINANCE_VIEW: "See profit, expenses, debts and stock value on the dashboard.",
    Perm.BILLING_MANAGE: "Change plan, pay and renew the subscription.",
    Perm.TEAM_MANAGE: "Invite staff, change roles, switch staff off.",
    Perm.ORG_CONFIGURE: "Change business settings and run onboarding.",
    Perm.AUDIT_VIEW: "Read the activity log.",
    Perm.SUMMARY_RECEIVE: "Receive the daily summary.",
    Perm.DATA_EXPORT_ALL: "Download all business data.",
    Perm.SELF_SERVICE_USE: "Use My work: own tasks, claims, requests and attendance.",
    Perm.SELF_SERVICE_REVIEW: "Approve or reject staff claims and requests.",
    Perm.TASKS_ASSIGN: "Assign tasks to team members.",
    Perm.ATTENDANCE_MANAGE: "Record daily attendance.",
}

ALL_PERMISSIONS = frozenset(CATALOGUE)

# Fail loudly at start-up if a Perm constant was added without a description.
_declared = {value for name, value in vars(Perm).items() if name.isupper()}
if _declared != set(CATALOGUE):
    raise ImproperlyConfigured(f"Perm and CATALOGUE differ: {sorted(_declared ^ set(CATALOGUE))}")


# =============================================================================
# 2. Role -> permissions (the only place roles are defined)
# =============================================================================

ROLE_PERMISSIONS = {
    "owner": ALL_PERMISSIONS,

    "accountant": frozenset({
        Perm.SALES_VIEW,
        Perm.INVENTORY_VIEW, Perm.INVENTORY_EXPORT,
        Perm.CUSTOMERS_VIEW, Perm.CUSTOMERS_ADD, Perm.CUSTOMERS_EDIT, Perm.CUSTOMERS_COLLECT,
        Perm.SUPPLIERS_VIEW, Perm.SUPPLIERS_MANAGE, Perm.SUPPLIERS_PAY,
        Perm.EXPENSES_VIEW, Perm.EXPENSES_RECORD, Perm.EXPENSES_VOID,
        Perm.REPORTS_VIEW, Perm.REPORTS_EXPORT, Perm.REPORTS_INVENTORY,
        Perm.FINANCE_VIEW,
        Perm.SELF_SERVICE_USE,
    }),

    "cashier": frozenset({
        Perm.SALES_VIEW, Perm.SALES_RECORD,
        Perm.CUSTOMERS_ADD,                     # add a credit customer at the counter
        Perm.SELF_SERVICE_USE,
    }),

    "stock_clerk": frozenset({
        Perm.INVENTORY_VIEW, Perm.INVENTORY_MANAGE, Perm.INVENTORY_RECEIVE,
        Perm.INVENTORY_ADJUST, Perm.INVENTORY_IMPORT, Perm.INVENTORY_EXPORT,
        Perm.REPORTS_INVENTORY,
        Perm.SELF_SERVICE_USE,
    }),
}


def permissions_for_role(role_slug):
    """The permissions a role slug grants. Unknown or empty slug: none."""
    return ROLE_PERMISSIONS.get(role_slug, frozenset())


def roles_with(permission):
    """Role slugs that hold `permission` (used to pick who gets the daily summary or staff requests)."""
    return [slug for slug, granted in ROLE_PERMISSIONS.items() if permission in granted]


# =============================================================================
# 3. Request helpers
# =============================================================================

def _role_slug(request):
    membership = getattr(request, "membership", None)
    return membership.role.slug if membership and membership.role_id else None


def request_permissions(request):
    """The current user's permissions for the active business (cached on the request)."""
    cached = getattr(request, "_cf_permissions", None)
    if cached is None:
        cached = permissions_for_role(_role_slug(request))
        request._cf_permissions = cached
    return cached


def has_permission(request, permission):
    return permission in request_permissions(request)


def _is_htmx(request):
    return request.headers.get("HX-Request") == "true"


def _send(request, target):
    """Redirect to a URL or URL name. HTMX gets HX-Redirect so the browser navigates."""
    url = resolve_url(target)
    if _is_htmx(request):
        response = HttpResponse(status=204)
        response["HX-Redirect"] = url
        return response
    return redirect(url)


def _to_login(request):
    response = redirect_to_login(request.get_full_path())
    if _is_htmx(request):
        empty = HttpResponse(status=204)
        empty["HX-Redirect"] = response.url
        return empty
    return response


# =============================================================================
# 4. Mixins
# =============================================================================

class PermissionRequiredMixin:
    """
    Require a named permission. Put it after LoginRequiredMixin:

        class X(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, View):
            required_permission = Perm.SALES_RECORD        # or a tuple = any of
    """

    required_permission = None
    permission_denied_redirect = "home"

    def get_required_permissions(self):
        wanted = self.required_permission
        if not wanted:
            raise ImproperlyConfigured(f"{type(self).__name__} must set required_permission.")
        wanted = (wanted,) if isinstance(wanted, str) else tuple(wanted)
        unknown = [p for p in wanted if p not in ALL_PERMISSIONS]
        if unknown:
            raise ImproperlyConfigured(f"{type(self).__name__}: unknown permission(s) {unknown}.")
        return wanted

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)

        wanted = self.get_required_permissions()
        granted = request_permissions(request)
        if not any(p in granted for p in wanted):
            logger.warning(
                "Permission denied: user=%s role=%s needs=%s path=%s",
                request.user.pk, _role_slug(request), wanted, request.path,
            )
            messages.error(
                request,
                "Your account role doesn't have access to that page. "
                "Ask your business owner if you think this is wrong.",
            )
            return _send(request, self.permission_denied_redirect)
        return super().dispatch(request, *args, **kwargs)


class RoleRequiredMixin:
    """
    LEGACY: per-view role lists. Still works; prefer PermissionRequiredMixin.
    Empty allowed_roles = any authenticated user.
    """

    allowed_roles = []
    permission_denied_redirect = "home"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)

        if self.allowed_roles and _role_slug(request) not in self.allowed_roles:
            messages.error(
                request,
                "Your account role doesn't have access to that page. "
                "Ask your business owner if you think this is wrong.",
            )
            return _send(request, self.permission_denied_redirect)
        return super().dispatch(request, *args, **kwargs)


class OrganizationMixin:
    """
    Exposes the current business via get_organization() and makes sure one was resolved (a
    superuser from createsuperuser has no Membership).
    """

    def get_organization(self):
        return self.request.organization

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)

        if not getattr(request, "organization", None):
            messages.error(
                request,
                "Your account isn't linked to a business yet. "
                "Create a Membership for this user in /admin/, or sign up for a new business account.",
            )
            return _send(request, "home")
        return super().dispatch(request, *args, **kwargs)


class SubscriptionWriteRequiredMixin:
    """
    Read-only mode: blocks writes (anything but GET/HEAD/OPTIONS) when the subscription is
    Restricted or Cancelled. Viewing and exporting stay open. Only someone who can manage billing
    is sent to the subscription page; everyone else gets one clear message and goes to the dashboard.
    """

    subscription_blocked_redirect = "subscription_detail"

    def dispatch(self, request, *args, **kwargs):
        if request.method not in SAFE_METHODS:
            subscription = getattr(request, "subscription", None)
            if subscription is not None and not subscription.can_write:
                if has_permission(request, Perm.BILLING_MANAGE):
                    messages.error(
                        request,
                        "Your subscription needs renewing before you can add new records. "
                        "You can still view and export your existing data.",
                    )
                    return _send(request, self.subscription_blocked_redirect)
                messages.error(
                    request,
                    "This business is in read-only mode. Ask the owner to renew the "
                    "subscription. Your data is safe.",
                )
                return _send(request, "home")
        return super().dispatch(request, *args, **kwargs)
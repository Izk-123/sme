"""
Request-scoped middleware for ChumaFlow. Order in settings.MIDDLEWARE matters:

    AuthenticationMiddleware                         (Django)
    django_otp.middleware.OTPMiddleware              (staff two-factor)
    AccountMiddleware                                (allauth)
    core.middleware.CurrentMembershipMiddleware
    core.middleware.AuditContextMiddleware
    accounts.middleware.DeviceSessionMiddleware
    accounts.middleware.StaffConsoleMiddleware
    subscriptions.middleware.SubscriptionMiddleware
    core.middleware.ForcePasswordChangeMiddleware
    core.middleware.EmailVerificationMiddleware

Rules:
  * Never touch request.user before AuthenticationMiddleware has run.
  * Never block a URL the user needs to unblock themselves.
  * Prefer redirecting to a safe page over 403.
  * Resolve URL names with django.urls.resolve(): request.resolver_match is NOT populated
    during the middleware request phase.
"""
from django.conf import settings
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse

from . import audit


def _resolved_url_name(request) -> str | None:
    """URL name of the current request, or None if it matches nothing."""
    try:
        return resolve(request.path_info).url_name
    except Resolver404:
        return None


# =============================================================================
# 1. CurrentMembershipMiddleware
# =============================================================================

class CurrentMembershipMiddleware:
    """
    Resolve which business the user is acting as and attach request.membership /
    request.organization. The first active membership wins until a business switcher exists;
    session key 'active_membership_id' is reserved for it (AcceptInvitationView sets it when
    someone joins a second business).

    The subscription and its plan are loaded in the same query, so SubscriptionMiddleware adds
    no extra query per request.
    """

    SESSION_KEY = "active_membership_id"
    RELATED = ("organization", "organization__subscription__plan", "role")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.membership = None
        request.organization = None

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            membership = None

            membership_id = request.session.get(self.SESSION_KEY)
            if membership_id:
                membership = (
                    user.memberships.filter(pk=membership_id, is_active=True)
                    .select_related(*self.RELATED).first()
                )
                if membership is None:
                    request.session.pop(self.SESSION_KEY, None)   # stale pointer

            if membership is None:
                membership = (
                    user.memberships.filter(is_active=True).select_related(*self.RELATED).first()
                )
                if membership is not None:
                    request.session[self.SESSION_KEY] = membership.pk

            request.membership = membership
            request.organization = membership.organization if membership else None

        return self.get_response(request)


# =============================================================================
# 2. AuditContextMiddleware (ADM-03)
# =============================================================================

class AuditContextMiddleware:
    """
    Remembers who is acting, from where, for which business, for the duration of the request, so
    signal handlers can write audit entries (core/audit_signals.py) without a request argument.
    Must run after CurrentMembershipMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        actor = user if user is not None and user.is_authenticated else None
        organization = getattr(request, "organization", None)
        token = audit.set_context(actor, audit.client_ip(request), getattr(organization, "pk", None))
        try:
            return self.get_response(request)
        finally:
            audit.reset_context(token)


# =============================================================================
# 3. ForcePasswordChangeMiddleware
# =============================================================================

class ForcePasswordChangeMiddleware:
    """
    If must_change_password is set, every request outside the allow-list goes to the
    change-password page. Path-prefix based: the allow-list is infrastructure.
      * The admin prefix follows settings.ADMIN_URL.
      * /staff/2fa is allowed so a staff member can finish two-factor first; without it, the
        password page and the two-factor page would send them back and forth forever.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.exempt = (
            "/change-password", "/logout", "/password-reset",
            "/" + getattr(settings, "ADMIN_URL", "admin/").strip("/"),
            "/static", "/media", "/invite", "/verify-email", "/staff/2fa",
        )

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user
            and user.is_authenticated
            and getattr(user, "must_change_password", False)
            and not any(request.path.startswith(p) for p in self.exempt)
        ):
            return redirect(reverse("change_password"))
        return self.get_response(request)


# =============================================================================
# 4. EmailVerificationMiddleware (SOFT GATE, SRS ACC-02 / ACCT-25)
# =============================================================================

class EmailVerificationMiddleware:
    """
    Verification never blocks a user from starting. Only risky actions are gated: inviting staff,
    subscription checkout, and anything that takes data out (exports). For everything else an
    unverified user passes and request.needs_verification drives a gentle banner.

    "Verified" means the contact was confirmed by EITHER channel (UserProfile.email_verified), so
    someone who confirmed their phone on WhatsApp is not held back.

    Skipped for anonymous users, staff users, and accounts with no email (phone-only accounts
    have nothing to verify).
    """

    GATED_URL_NAMES = {
        "invite_employee",
        "initiate_subscription_checkout",
        "export_business_pdf",
        "export_profit_loss_pdf",
        "export_profit_loss_excel",
        "product_export",
        "export_business_data",     # all business data as a ZIP
        "export_my_data",           # a person's own data
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.needs_verification = False

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not user.is_staff and user.email:
            profile = getattr(user, "profile", None)
            if profile is not None and not profile.email_verified:
                request.needs_verification = True
                if _resolved_url_name(request) in self.GATED_URL_NAMES:
                    return redirect("verify_email_required")

        return self.get_response(request)
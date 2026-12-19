"""
Accounts HTTP layer. Business rules live in accounts.services; these views collect input,
call a service and choose the next page.

  * request.organization / request.membership come from CurrentMembershipMiddleware.
  * Access is declared with core.permissions (required_permission), never role lists.
  * login() always names its backend: two backends are configured, so a bare login() raises.
  * Verification sends are best-effort and throttled; a failed send never breaks signup.
"""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.core import signing
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, ListView, RedirectView

from core.audit import client_ip, record
from core.models import AuditAction
from core.permissions import (
    OrganizationMixin, Perm, PermissionRequiredMixin, SubscriptionWriteRequiredMixin, permissions_for_role,
)

from . import devices, services, throttle
from .forms import (
    AcceptInvitationForm, CompleteSignupForm, IdentityDocumentForm, InviteEmployeeForm, LoginForm,
    NotificationPreferenceForm, PasswordResetRequestForm, PhoneNumberForm, ProfileForm, SignupForm,
    StyledPasswordChangeForm, StyledSetPasswordForm, TeamMemberForm, UserPreferenceForm,
)
from .models import Invitation, Membership, NotificationPreference, UserPreference, UserProfile
from .verification import CHANNEL_EMAIL, CHANNEL_WHATSAPP, read_token, send_verification, send_verification_email

logger = logging.getLogger(__name__)

BACKEND = "accounts.backends.IdentifierBackend"
BUSY = "Please wait a moment before trying again."


# =============================================================================
# 1. SIGNUP + CONTACT VERIFICATION
# =============================================================================

class SignupView(CreateView):
    """
    Creates user, profile, business and owner membership, signs the owner in, and sends the
    confirmation link by the chosen channel. Verification is a SOFT gate (ACCT-25): the owner
    goes straight to onboarding and is only asked to confirm for risky actions.
    """

    form_class = SignupForm
    template_name = "accounts/signup.html"
    success_url = reverse_lazy("onboarding")

    def post(self, request, *args, **kwargs):
        # Each signup creates a business, so cap them per address (10 per hour).
        if not throttle.allow("signup", client_ip(request) or "unknown", limit=10, window=3600):
            messages.error(request, "Too many signups from this connection. Try again later.")
            return redirect("signup")
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            user = form.save()
        except IntegrityError:
            messages.error(self.request, "That username was just taken. Please try again.")
            return self.form_invalid(form)

        login(self.request, user, backend=BACKEND)

        channel = form.cleaned_data["verification_channel"]
        label = "email" if channel == CHANNEL_EMAIL else "WhatsApp"
        if send_verification(user, channel):
            messages.info(self.request, f"Check your {label} to confirm your account.")
        else:
            messages.warning(self.request, f"We couldn't send your {label} confirmation right now. You can try again from Settings.")
        return redirect(self.success_url)


class VerifyEmailView(View):
    """
    Public: the link from either channel. services.confirm_contact() decides what it proves:
    an email link proves the email address; a WhatsApp link proves that phone number only.
    """

    def get(self, request, token):
        try:
            data = read_token(token)
        except signing.SignatureExpired:
            messages.error(request, "That confirmation link has expired. Request a new one from Settings.")
            return redirect("login")
        except signing.BadSignature:
            messages.error(request, "That confirmation link isn't valid.")
            return redirect("login")

        was_confirmed = UserProfile.objects.filter(user_id=data.user_id, email_verified=True).exists()
        try:
            kind = services.confirm_contact(data)
        except services.ServiceError as error:
            messages.error(request, str(error))
            return redirect("settings" if request.user.is_authenticated else "login")

        messages.success(request, {"email": "Email confirmed.", "phone": "Phone confirmed."}.get(kind, "Account confirmed."))
        if not request.user.is_authenticated:
            return redirect("login")

        org = getattr(request, "organization", None)
        if not was_confirmed and org is not None and not org.onboarding_completed:
            return redirect("onboarding")
        return redirect("home")


class ResendVerificationEmailView(LoginRequiredMixin, View):
    """
    POST from Settings. `?force=email` or `?force=whatsapp` overrides the stored preference (so a
    WhatsApp user can still prove their email, which Google linking needs). Throttled: one send
    a minute and ten a day per user.
    """

    def post(self, request):
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        settings_url = f"{reverse('settings')}#security"

        phone = request.user.phone_numbers.filter(is_primary=True).first()
        if profile.email_verified and request.user.email_address_verified and (phone is None or phone.is_verified):
            messages.info(request, "Everything is already confirmed.")
            return redirect(settings_url)

        forced = request.GET.get("force")
        channel = forced if forced in (CHANNEL_EMAIL, CHANNEL_WHATSAPP) else (profile.preferred_verification_channel or CHANNEL_EMAIL)
        label = "email" if channel == CHANNEL_EMAIL else "WhatsApp"

        if channel == CHANNEL_EMAIL and not request.user.email:
            messages.error(request, "Add an email address in the Contact tab first.")
            return redirect(settings_url)
        if channel == CHANNEL_WHATSAPP and phone is None:
            messages.error(request, "Add a WhatsApp number in the Contact tab first.")
            return redirect(settings_url)

        if not (throttle.allow("verify-minute", request.user.pk, 1, 60)
                and throttle.allow("verify-day", request.user.pk, 10, 86400)):
            messages.warning(request, BUSY)
            return redirect(settings_url)

        if send_verification(request.user, channel, phone=phone if channel == CHANNEL_WHATSAPP else None):
            messages.success(request, f"Confirmation link sent by {label}.")
        else:
            messages.error(request, f"Couldn't send the {label} confirmation right now. Try again shortly.")
        return redirect(settings_url)


class VerifyEmailRequiredView(LoginRequiredMixin, View):
    """Where the soft gate sends someone who tried a risky action (invite, pay, export) unconfirmed."""

    template_name = "accounts/verify_email_required.html"

    def get(self, request):
        return render(request, self.template_name)


# =============================================================================
# 2. SIGN-IN, PASSWORDS
# =============================================================================

class BusinessLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def get_success_url(self):
        # A safe ?next= (for example an invitation link) wins; otherwise the router decides.
        return self.get_redirect_url() or reverse("post_login_router")


class ChangePasswordView(LoginRequiredMixin, PasswordChangeView):
    """
    Change your own password (also where must_change_password sends you). This session stays
    signed in; every OTHER device is signed out (ACCT-17).
    """

    form_class = StyledPasswordChangeForm
    template_name = "accounts/change_password.html"
    success_url = reverse_lazy("home")

    def form_valid(self, form):
        response = super().form_valid(form)          # rotates this session's auth hash
        user = self.request.user
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
        devices.register_device(self.request, user)
        devices.sign_out_other_devices(user, keep_key=self.request.session.session_key)
        record(AuditAction.PASSWORD_CHANGED, request=self.request, target=user, summary=f"{user.username} changed their password")
        services.send_security_alert(user, kind="password_changed")
        messages.success(self.request, "Password changed. Other devices were signed out.")
        return response


class PasswordResetRequestView(View):
    """
    Forgot password (ACCT-43). The reply is IDENTICAL whether or not an account matched, and a
    link only goes to a VERIFIED email or phone of that account. Limited per person and per address.
    """

    template_name = "accounts/password_reset_request.html"

    def get(self, request):
        return render(request, self.template_name, {"form": PasswordResetRequestForm()})

    def post(self, request):
        form = PasswordResetRequestForm(request.POST)
        if form.is_valid():
            identifier = form.cleaned_data["identifier"]
            if (throttle.allow("reset-id", throttle.canonical(identifier), 5, 3600)
                    and throttle.allow("reset-ip", client_ip(request) or "unknown", 20, 3600)):
                services.request_password_reset(identifier)
            messages.info(request, "If that matches an account with a confirmed email or phone, we have sent a link to reset the password.")
            return redirect("login")
        return render(request, self.template_name, {"form": form})


class PasswordResetConfirmView(View):
    """The one-time link, for self-service resets and for resets an owner issued to staff (ACCT-44)."""

    template_name = "accounts/password_reset_confirm.html"

    def get(self, request, uidb64, token):
        user = services.user_from_reset(uidb64, token)
        if user is None:
            return render(request, self.template_name, {"invalid": True})
        return render(request, self.template_name, {"form": StyledSetPasswordForm(user)})

    def post(self, request, uidb64, token):
        user = services.user_from_reset(uidb64, token)
        if user is None:
            return render(request, self.template_name, {"invalid": True})
        form = StyledSetPasswordForm(user, request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        form.save()
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
        devices.sign_out_all_devices(user)            # a reset ends every existing session
        record(AuditAction.PASSWORD_CHANGED, request=request, actor=user, target=user,
               organization=user.memberships.values_list("organization_id", flat=True).first(),
               summary=f"{user.username} set a new password with a reset link")
        services.send_security_alert(user, kind="password_changed")
        messages.success(request, "Password changed. Sign in with your new password.")
        return redirect("login")


# =============================================================================
# 3. POST-LOGIN ROUTING
# =============================================================================

class PostLoginRouterView(LoginRequiredMixin, View):
    """
    One landing point after ANY sign-in (ours and Google's):
      never had a business               -> complete signup
      had one, every membership is off   -> signed out with a clear message (ACCT-16)
      owner of an unfinished business    -> onboarding
      otherwise                          -> dashboard
    """

    def get(self, request):
        memberships = request.user.memberships
        active = memberships.filter(is_active=True).select_related("organization", "role").first()

        if active is None:
            if memberships.exists():
                logout(request)            # flush the session first, then add the message
                messages.error(request, "Your access to this business has been switched off. Ask the business owner to switch it back on.")
                return redirect("login")
            return redirect("complete_signup")

        can_configure = Perm.ORG_CONFIGURE in permissions_for_role(active.role.slug)
        if can_configure and not active.organization.onboarding_completed:
            return redirect("onboarding")
        return redirect("home")


class CompleteSignupView(LoginRequiredMixin, View):
    """New Google users with no business yet. Anyone who ever had a membership goes back to the router."""

    template_name = "accounts/complete_signup.html"

    def get(self, request):
        if request.user.memberships.exists():
            return redirect("post_login_router")
        return render(request, self.template_name, {"form": CompleteSignupForm(user=request.user)})

    def post(self, request):
        if request.user.memberships.exists():
            return redirect("post_login_router")
        form = CompleteSignupForm(request.POST, user=request.user)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        organization = form.save()
        messages.success(request, f"Welcome! {organization.name} is ready to set up.")
        return redirect("onboarding")


# =============================================================================
# 4. "MY ACCOUNT"
# =============================================================================

class ProfileRedirectView(LoginRequiredMixin, RedirectView):
    pattern_name = "settings"
    permanent = False


class SettingsView(LoginRequiredMixin, View):
    """Profile, Contact, Identity, Security, Notifications, Preferences and Businesses tabs. Each tab posts its own form_name."""

    template_name = "accounts/settings.html"
    FORM_TAB = {"profile": "profile", "phone": "contact", "identity": "identity",
                "preferences": "preferences", "notifications": "notifications"}
    FORM_KEY = {"profile": "profile_form", "phone": "phone_form", "identity": "identity_form",
                "preferences": "preference_form", "notifications": "notification_form"}

    def _build_forms(self, request, submitted=None, data=None, files=None):
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        preferences, _ = UserPreference.objects.get_or_create(user=request.user)
        notification_prefs, _ = NotificationPreference.objects.get_or_create(user=request.user)

        def bound(name):
            return data if submitted == name else None

        def bound_files(name):
            return files if submitted == name else None

        return {
            "profile": profile,
            "profile_form": ProfileForm(bound("profile"), bound_files("profile"), instance=profile, user=request.user),
            "phone_form": PhoneNumberForm(bound("phone"), user=request.user),
            "identity_form": IdentityDocumentForm(bound("identity"), bound_files("identity"), user=request.user),
            "preference_form": UserPreferenceForm(bound("preferences"), instance=preferences),
            "notification_form": NotificationPreferenceForm(bound("notifications"), instance=notification_prefs),
        }

    def get(self, request):
        return self._render(request, self._build_forms(request))

    def post(self, request):
        name = request.POST.get("form_name")
        forms = self._build_forms(request, submitted=name, data=request.POST, files=request.FILES)
        key = self.FORM_KEY.get(name)
        if key and forms[key].is_valid():
            forms[key].save()
            messages.success(request, "Saved.")
            return redirect(f"{reverse('settings')}#{self.FORM_TAB[name]}")
        return self._render(request, forms)

    def _render(self, request, forms):
        context = dict(forms)
        context.update({
            "memberships": request.user.memberships.select_related("organization", "role"),
            "phone_numbers": request.user.phone_numbers.all(),
            "identities": request.user.identity_documents.all(),        # templates show .masked_number
            "primary_phone": request.user.phone_numbers.filter(is_primary=True).first(),
        })
        return render(request, self.template_name, context)


# =============================================================================
# 5. TEAM (permission: team.manage)
# =============================================================================

class TeamMixin(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin):
    """Every team view: needs team.manage and is scoped to request.organization."""

    required_permission = Perm.TEAM_MANAGE

    def get_member(self, pk):
        return get_object_or_404(
            Membership.objects.select_related("user", "role", "user__profile"),
            pk=pk, organization=self.request.organization,
        )


class TeamListView(TeamMixin, ListView):
    template_name = "accounts/team_list.html"
    context_object_name = "memberships"

    def get_queryset(self):
        # Inactive members stay visible so they can be switched back on.
        return (
            Membership.objects.filter(organization=self.request.organization)
            .exclude(user=self.request.user)
            .select_related("user", "role", "user__profile").order_by("user__username")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["pending_invitations"] = (
            Invitation.objects.pending().filter(organization=self.request.organization).select_related("role")
        )
        return context


class InviteEmployeeView(TeamMixin, SubscriptionWriteRequiredMixin, View):
    """Creates an invitation through services.create_invitation (plan limit included)."""

    template_name = "accounts/invite_employee.html"

    def get(self, request):
        return render(request, self.template_name, {"form": InviteEmployeeForm(organization=request.organization)})

    def post(self, request):
        form = InviteEmployeeForm(request.POST, organization=request.organization)
        if form.is_valid():
            try:
                invitation = services.create_invitation(
                    organization=request.organization, role=form.cleaned_data["role"], invited_by=request.user,
                    full_name=form.cleaned_data["full_name"], phone=form.cleaned_data["phone_number"],
                    email=form.cleaned_data["email"],
                )
            except services.InvitationError as error:
                form.add_error(None, str(error))
            else:
                path = reverse("accept_invitation", kwargs={"token": invitation.token})
                request.session["last_invite_link"] = f"{settings.BASE_URL.rstrip('/')}{path}"
                request.session["last_invite_name"] = invitation.full_name
                return redirect("invite_success")
        return render(request, self.template_name, {"form": form})


class InviteSuccessView(TeamMixin, View):
    """Shows the new invite link ONCE, then clears it from the session."""

    def get(self, request):
        link = request.session.pop("last_invite_link", None)
        name = request.session.pop("last_invite_name", None)
        if not link:
            return redirect("team_list")
        return render(request, "accounts/invite_success.html", {"invite_link": link, "invite_name": name})


class RevokeInvitationView(TeamMixin, View):
    def post(self, request, pk):
        invitation = get_object_or_404(Invitation, pk=pk, organization=request.organization)
        try:
            services.revoke_invitation(invitation, by=request.user)
            messages.success(request, f"Invitation for {invitation.full_name} revoked.")
        except services.InvitationError as error:
            messages.error(request, str(error))
        return redirect("team_list")


class TeamMemberEditView(TeamMixin, View):
    """Edit a team member's details and role. Owners (and yourself) can't be edited here."""

    template_name = "accounts/team_member_edit.html"

    def _load(self, pk):
        membership = self.get_member(pk)
        if membership.role.slug == "owner" or membership.user_id == self.request.user.pk:
            return None
        return membership

    def get(self, request, pk):
        membership = self._load(pk)
        if membership is None:
            messages.error(request, "That person can't be edited here.")
            return redirect("team_list")
        return render(request, self.template_name, {"membership": membership, "form": TeamMemberForm(membership=membership)})

    def post(self, request, pk):
        membership = self._load(pk)
        if membership is None:
            return redirect("team_list")
        form = TeamMemberForm(request.POST, membership=membership)
        if form.is_valid():
            try:
                form.save(changed_by=request.user)
            except services.ServiceError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, "Saved.")
                return redirect("team_list")
        return render(request, self.template_name, {"membership": membership, "form": form})


class ToggleEmployeeActiveView(TeamMixin, View):
    """Switch a person on or off. Never deletes, never switches off the last owner."""

    def post(self, request, pk):
        membership = self.get_member(pk)
        try:
            updated = services.set_membership_active(membership, not membership.is_active, by=request.user)
        except services.ServiceError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"{membership.user.username} is now {'active' if updated.is_active else 'inactive'}.")
        return redirect("team_list")


class ResetAccessView(TeamMixin, SubscriptionWriteRequiredMixin, View):
    """
    Issue a one-time reset link for a team member (ACCT-44). The owner passes it on; the employee
    chooses their own password. A password is never generated or shown.
    """

    def post(self, request, pk):
        membership = self.get_member(pk)
        if membership.role.slug == "owner" or membership.user_id == request.user.pk:
            messages.error(request, "Access for this account can't be reset here.")
            return redirect("team_list")
        request.session["last_reset_link"] = services.make_reset_link(membership.user)
        request.session["last_reset_name"] = membership.user.username
        record(AuditAction.ACCESS_RESET, request=request, target=membership,
               summary=f"Reset link issued for {membership.user.username}")
        return redirect("reset_access_done")


class ResetAccessDoneView(TeamMixin, View):
    """Shows the reset link ONCE."""

    def get(self, request):
        link = request.session.pop("last_reset_link", None)
        name = request.session.pop("last_reset_name", None)
        if not link:
            return redirect("team_list")
        return render(request, "accounts/reset_access_done.html", {"reset_link": link, "member_name": name})


# =============================================================================
# 6. INVITATION ACCEPTANCE (public)
# =============================================================================

class AcceptInvitationView(View):
    """
    The single-use link an owner shares. Two ways to accept (ACCT-61):
      * signed in      -> "Join with my account" adds a membership to the existing user;
      * not signed in  -> choose a username and password (validated) to create an account, or
                          sign in first (the page links to login with ?next=).
    """

    template_name = "accounts/accept_invitation.html"

    def _invitation(self, token):
        return get_object_or_404(Invitation.objects.select_related("organization", "role"), token=token)

    def get(self, request, token):
        invitation = self._invitation(token)
        if not invitation.is_valid:
            return render(request, self.template_name, {"invitation": invitation, "expired": True})
        context = {"invitation": invitation, "can_join_existing": request.user.is_authenticated}
        if not request.user.is_authenticated:
            context["form"] = AcceptInvitationForm(invitation=invitation)   # no username pre-fill
        return render(request, self.template_name, context)

    def post(self, request, token):
        invitation = self._invitation(token)
        if not invitation.is_valid:
            return render(request, self.template_name, {"invitation": invitation, "expired": True})

        if request.user.is_authenticated:
            return self._join_existing(request, invitation)

        form = AcceptInvitationForm(request.POST, invitation=invitation)
        if not form.is_valid():
            return render(request, self.template_name, {"invitation": invitation, "form": form})
        try:
            user, _ = services.accept_invitation(
                token, username=form.cleaned_data["username"], password=form.cleaned_data["password1"],
            )
        except services.InvitationError as error:
            return render(request, self.template_name, {"invitation": invitation, "form": form, "error": str(error)})
        except IntegrityError:
            form.add_error("username", "That username was just taken. Try another.")
            return render(request, self.template_name, {"invitation": invitation, "form": form})

        if user.email and not send_verification_email(user):
            messages.warning(request, "We couldn't send a verification email right now. You can resend it from Settings.")
        login(request, user, backend=BACKEND)
        messages.success(request, "Welcome! Your account is ready.")
        return redirect("home")

    def _join_existing(self, request, invitation):
        try:
            _, membership = services.accept_invitation(invitation.token, existing_user=request.user)
        except services.InvitationError as error:
            messages.error(request, str(error))
            return redirect("home")
        request.session["active_membership_id"] = membership.pk      # switch to the new business
        messages.success(request, f"You joined {invitation.organization.name}.")
        return redirect("home")
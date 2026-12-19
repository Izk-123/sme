"""
Forms for the accounts app. Every failure says which field and what to do next, EXCEPT
sign-in, which deliberately gives one generic message (ACCT-12).
"""
from math import ceil

from django import forms
from django.contrib.auth import authenticate, password_validation
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from core.audit import client_ip, record
from core.forms import BootstrapFormMixin
from core.models import AuditAction
from organizations.models import Organization

from . import services, throttle
from .email_normalization import normalize_email
from .models import (
    EmployeeProfile, IdentityDocument, Membership, NotificationPreference, PhoneNumber,
    Role, User, UserPreference, UserProfile,
)
from .phones import phone_variants, to_e164
from .validators import validate_username

MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _check_image(image, label):
    if not image:
        return image
    if getattr(image, "size", 0) > MAX_IMAGE_BYTES:
        raise forms.ValidationError(f"That image is too large. Keep it under {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    content_type = getattr(image, "content_type", "") or ""
    if content_type and not content_type.startswith("image/"):
        raise forms.ValidationError(f"Only image files (JPG, PNG, GIF, WebP) can be used as a {label}.")
    return image


def _phone_for_form(raw, *, exclude_user=None):
    """
    Validate a typed number: a Malawi mobile, not CONFIRMED on another account. An unconfirmed
    claim never blocks (ACCT-07): proof wins. Returns E.164.
    """
    e164 = to_e164(raw)
    if e164 is None:
        raise forms.ValidationError("That doesn't look like a Malawi mobile number. Try 088 123 4567.")
    taken = PhoneNumber.objects.filter(number__in=phone_variants(raw), is_verified=True)
    if exclude_user is not None:
        taken = taken.exclude(user=exclude_user)
    if taken.exists():
        raise forms.ValidationError("This number is already confirmed on another account. Sign in there, or contact support.")
    return e164


def _email_proven_elsewhere(email, exclude_pk=None):
    query = User.objects.filter(email_address_verified=True).filter(
        Q(email_normalized=normalize_email(email)) | Q(email__iexact=email)
    )
    return query.exclude(pk=exclude_pk).exists() if exclude_pk else query.exists()


# =============================================================================
# AUTHENTICATION
# =============================================================================

class LoginForm(BootstrapFormMixin, AuthenticationForm):
    """
    One box for phone, email or username (ACCT-10). Wrong password, missing account and a
    switched-off account all give the SAME message (ACCT-12). Attempts are limited per
    identifier and per address (ACCT-13); the backend does the counting.
    """

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "That phone, email, username or password isn't right. Check it and try again.",
        "throttled": "Too many attempts. Try again in %(minutes)d minute(s).",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Phone, email or username"
        self.fields["username"].widget.attrs.update({"autocomplete": "username", "autocapitalize": "none"})

    def clean(self):
        identifier = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if identifier and password:
            ip = client_ip(self.request) if self.request else None
            wait = throttle.login_blocked_for(identifier, ip)
            if wait:
                raise ValidationError(
                    self.error_messages["throttled"], code="throttled", params={"minutes": max(1, ceil(wait / 60))},
                )
            self.user_cache = authenticate(self.request, username=identifier, password=password)
            if self.user_cache is None:
                raise ValidationError(self.error_messages["invalid_login"], code="invalid_login")
            self.confirm_login_allowed(self.user_cache)
        return self.cleaned_data


class StyledPasswordChangeForm(BootstrapFormMixin, PasswordChangeForm):
    """Django's PasswordChangeForm, Bootstrap-styled."""


class StyledSetPasswordForm(BootstrapFormMixin, SetPasswordForm):
    """Choose a new password without the old one (reset links)."""


class PasswordResetRequestForm(BootstrapFormMixin, forms.Form):
    identifier = forms.CharField(max_length=254, label="Phone, email or username")


class ProfilePhotoWidget(forms.ClearableFileInput):
    """Drag-and-drop photo dropzone. Markup only: behaviour is in static/js/app.js (cf-photo-drop)."""

    template_name = "accounts/widgets/profile_photo_drop.html"
    initial_text = ""
    input_text = ""
    clear_checkbox_label = "Remove photo"

    def __init__(self, attrs=None):
        defaults = {"accept": "image/*", "class": "cf-photo-drop__input"}
        defaults.update(attrs or {})
        super().__init__(defaults)


# =============================================================================
# SIGNUP
# =============================================================================

class SignupForm(BootstrapFormMixin, UserCreationForm):
    """
    Creates the user, profile, business and owner membership in one step (ACCT-01, 02). The chosen
    channel decides which contact is required. A signup is refused only when the phone or email is
    already PROVEN elsewhere, so nobody can lock out a real owner by typing their number first (ACCT-07).
    """

    first_name = forms.CharField(max_length=150, label="First name")
    middle_name = forms.CharField(max_length=150, required=False, label="Middle name")
    last_name = forms.CharField(max_length=150, label="Last name")
    full_name = forms.CharField(
        max_length=150, required=False, label="Full name",
        help_text="How you'd like to appear, for example 'Dr. John Smith'. Leave blank to use your first and last name.",
    )
    business_name = forms.CharField(max_length=200, label="Business name")
    business_type = forms.ChoiceField(choices=Organization.BUSINESS_TYPES, initial="retail", label="Type of business")
    verification_channel = forms.ChoiceField(
        choices=[("email", "Email"), ("whatsapp", "WhatsApp")], initial="email",
        widget=forms.RadioSelect, label="How should we send your confirmation link?",
    )
    email = forms.EmailField(required=False)
    phone_number = forms.CharField(max_length=20, required=False, label="WhatsApp number", help_text="e.g. 088 123 4567")
    terms = forms.BooleanField(required=True, label="I agree to the terms and conditions",
                               error_messages={"required": "You must agree before submitting."})

    error_messages = {**UserCreationForm.error_messages, "password_mismatch": "Those passwords don't match. Check both fields."}

    class Meta:
        model = User
        fields = ("username",)

    def clean_first_name(self):
        value = self.cleaned_data.get("first_name", "").strip()
        if not value:
            raise forms.ValidationError("Enter your first name.")
        return value

    def clean_last_name(self):
        value = self.cleaned_data.get("last_name", "").strip()
        if not value:
            raise forms.ValidationError("Enter your last name.")
        return value

    def clean_full_name(self):
        return self.cleaned_data.get("full_name", "").strip()

    def clean_username(self):
        username = validate_username(self.cleaned_data.get("username", ""))
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(f"'{username}' is already taken. Try a different one.")
        return username

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip()
        if email and _email_proven_elsewhere(email):
            raise forms.ValidationError(
                "This email address is already confirmed on another account. Sign in instead, or "
                "contact support on WhatsApp if it is yours and you can't reach that account."
            )
        return email

    def clean_phone_number(self):
        raw = self.cleaned_data.get("phone_number", "").strip()
        return _phone_for_form(raw) if raw else ""

    def clean(self):
        cleaned = super().clean()
        channel = cleaned.get("verification_channel")
        if channel == "email" and not cleaned.get("email"):
            self.add_error("email", "Enter your email address, or choose WhatsApp instead.")
        elif channel == "whatsapp" and not cleaned.get("phone_number"):
            self.add_error("phone_number", "Enter your WhatsApp number, or choose email instead.")
        return cleaned

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data.get("email", "")      # User.save() fills email_normalized
        if not commit:
            return user
        user.save()

        UserProfile.objects.create(
            user=user,
            first_name=self.cleaned_data["first_name"], middle_name=self.cleaned_data["middle_name"],
            last_name=self.cleaned_data["last_name"], preferred_name=self.cleaned_data["full_name"],
            preferred_verification_channel=self.cleaned_data["verification_channel"],
        )
        if self.cleaned_data.get("phone_number"):
            PhoneNumber.objects.create(user=user, number=self.cleaned_data["phone_number"], is_primary=True)

        organization = Organization.objects.create(
            name=self.cleaned_data["business_name"], business_type=self.cleaned_data["business_type"],
        )
        Membership.objects.create(user=user, organization=organization, role=Role.get_system("owner"), is_active=True)
        return user


class CompleteSignupForm(BootstrapFormMixin, forms.Form):
    """Second half of a Google signup: the one thing Google can't tell us, the business name."""

    business_name = forms.CharField(max_length=200, label="Business name")
    business_type = forms.ChoiceField(choices=Organization.BUSINESS_TYPES, initial="retail", label="Type of business")
    first_name = forms.CharField(max_length=150, required=False, label="First name")
    last_name = forms.CharField(max_length=150, required=False, label="Last name")

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        profile = getattr(user, "profile", None)
        if profile is not None:
            if not profile.first_name:
                self.fields["first_name"].required = True
                self.fields["first_name"].initial = user.first_name or ""
            if not profile.last_name:
                self.fields["last_name"].required = True
                self.fields["last_name"].initial = user.last_name or ""

    def clean_business_name(self):
        name = self.cleaned_data.get("business_name", "").strip()
        if not name:
            raise forms.ValidationError("Enter your business name.")
        return name

    @transaction.atomic
    def save(self):
        profile, changed = self.user.profile, []
        for field in ("first_name", "last_name"):
            if self.cleaned_data.get(field) and not getattr(profile, field):
                setattr(profile, field, self.cleaned_data[field])
                changed.append(field)
        if changed:
            profile.save(update_fields=changed)

        organization = Organization.objects.create(
            name=self.cleaned_data["business_name"], business_type=self.cleaned_data["business_type"],
        )
        Membership.objects.create(user=self.user, organization=organization, role=Role.get_system("owner"), is_active=True)
        return organization


# =============================================================================
# PROFILE & CONTACT
# =============================================================================

class ProfileForm(BootstrapFormMixin, forms.ModelForm):
    """
    The "Edit profile" tab: UserProfile plus the user's email and primary phone.
      * Changing or removing the EMAIL, or changing the primary PHONE, needs your current
        password (ACCT-25). Google-only accounts have no password and are exempt.
      * A different email address clears the proof (User.save does it); a case or Gmail-dot change doesn't.
      * A different primary phone clears that number's verified status (PhoneNumber.save does it).
      * Only the field NAMES that changed are written to the audit log, never the values.
    """

    email = forms.EmailField(required=False)
    phone_number = forms.CharField(max_length=20, required=False, label="Primary phone")
    current_password = forms.CharField(
        required=False, widget=forms.PasswordInput(render_value=False), label="Current password",
        help_text="Needed only when you change your email or primary phone.",
    )

    class Meta:
        model = UserProfile
        fields = ["first_name", "middle_name", "last_name", "preferred_name", "date_of_birth", "gender",
                  "profile_photo", "address", "city", "district", "country"]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"}), "profile_photo": ProfilePhotoWidget()}

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user is not None and not self.is_bound:
            self.fields["email"].initial = user.email
            primary = user.phone_numbers.filter(is_primary=True).first()
            if primary:
                self.fields["phone_number"].initial = primary.number

    def clean_profile_photo(self):
        return _check_image(self.cleaned_data.get("profile_photo"), "profile photo")

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip()
        if email and _email_proven_elsewhere(email, exclude_pk=self.user.pk):
            raise forms.ValidationError("This email address is already confirmed on another account.")
        return email

    def clean_phone_number(self):
        raw = self.cleaned_data.get("phone_number", "").strip()
        return _phone_for_form(raw, exclude_user=self.user) if raw else ""

    def _contact_changes(self):
        """Names of the contact fields this submission would change."""
        changes = []
        if normalize_email(self.cleaned_data.get("email", "")) != self.user.email_normalized:
            changes.append("email")
        number = self.cleaned_data.get("phone_number", "")
        primary = self.user.phone_numbers.filter(is_primary=True).first()
        if number and (primary is None or primary.number != number):
            changes.append("phone")
        return changes

    def clean(self):
        cleaned = super().clean()
        if self.user is not None and not self.errors and self._contact_changes():
            # Re-authentication protects a hijacked session from taking over the contact details.
            if self.user.has_usable_password() and not self.user.check_password(cleaned.get("current_password") or ""):
                self.add_error("current_password", "Enter your current password to change your email or phone.")
        return cleaned

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit=commit)
        if not (commit and self.user is not None):
            return profile

        changed = []
        new_email = self.cleaned_data.get("email", "")
        if new_email != self.user.email:
            address_changed = normalize_email(new_email) != self.user.email_normalized
            self.user.email = new_email
            self.user.save(update_fields=["email"])           # clears the proof if the address really changed
            if address_changed:
                changed.append("email")
                # The contact stays confirmed only if a phone is.
                profile.email_verified = self.user.phone_numbers.filter(is_verified=True).exists()
                profile.save(update_fields=["email_verified"])

        number = self.cleaned_data.get("phone_number")
        if number:
            primary = self.user.phone_numbers.filter(is_primary=True).first()
            if primary is None or primary.number != number:
                existing = self.user.phone_numbers.filter(number=number).first()
                if existing:                                  # promote a number they already have
                    existing.is_primary = True
                    existing.save()
                elif primary is None:
                    PhoneNumber.objects.create(user=self.user, number=number, is_primary=True)
                else:
                    primary.number = number                   # PhoneNumber.save() clears is_verified
                    primary.save()
                changed.append("phone")

        if changed:
            record(AuditAction.CONTACT_CHANGED, actor=self.user, target=self.user,
                   organization=self.user.memberships.values_list("organization_id", flat=True).first(),
                   summary=f"{self.user.username} changed their {' and '.join(changed)}",
                   changes={"fields": changed})
        return profile


class PhoneNumberForm(BootstrapFormMixin, forms.ModelForm):
    """Adds one more phone number (Contact tab)."""

    class Meta:
        model = PhoneNumber
        fields = ["number", "type", "is_primary"]

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_number(self):
        e164 = _phone_for_form(self.cleaned_data.get("number", ""), exclude_user=self.user)
        if self.user is not None and self.user.phone_numbers.filter(number=e164).exists():
            raise forms.ValidationError("You already added this number.")
        return e164

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.user = self.user
        if commit:
            instance.save()
        return instance


class IdentityDocumentForm(BootstrapFormMixin, forms.ModelForm):
    """Adds one optional identity document (Identity tab). The number is masked everywhere it is shown."""

    class Meta:
        model = IdentityDocument
        fields = ["document_type", "document_number", "document_photo", "issue_date", "expiry_date"]
        widgets = {"issue_date": forms.DateInput(attrs={"type": "date"}), "expiry_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_document_photo(self):
        return _check_image(self.cleaned_data.get("document_photo"), "document photo")

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.user = self.user
        if commit:
            instance.save()
        return instance


# =============================================================================
# PREFERENCES
# =============================================================================

class UserPreferenceForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = UserPreference
        fields = ["theme", "language", "timezone", "compact_mode"]
        widgets = {"theme": forms.RadioSelect}


class NotificationPreferenceForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = NotificationPreference
        fields = ["daily_sales_summary", "sale_alerts", "low_stock_alert", "out_of_stock_alert",
                  "payment_overdue", "customer_payment_received", "new_login_alert",
                  "password_changed_alert", "push_notifications", "email_notifications"]


# =============================================================================
# TEAM & INVITATIONS
# =============================================================================

class InviteEmployeeForm(BootstrapFormMixin, forms.Form):
    """
    Name, contact and role for a new team member. The plan limit and duplicate checks are in
    services.create_invitation(), shared with onboarding. An existing ChumaFlow account is
    allowed: the invitee can accept with it (ACCT-61).
    """

    full_name = forms.CharField(max_length=200)
    phone_number = forms.CharField(max_length=20, required=False, help_text="e.g. 088 123 4567")
    email = forms.EmailField(required=False)
    role = forms.ModelChoiceField(queryset=Role.objects.none())

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.fields["role"].queryset = (
            Role.objects.filter(Q(organization__isnull=True) | Q(organization=organization)).exclude(slug="owner")
        )

    def clean_phone_number(self):
        raw = self.cleaned_data.get("phone_number", "").strip()
        if raw and to_e164(raw) is None:
            raise forms.ValidationError("That doesn't look like a Malawi mobile number. Try 088 123 4567.")
        return raw

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("phone_number") and not cleaned.get("email") and not self.errors:
            raise forms.ValidationError("Provide a phone number or an email so they can be reached.")
        return cleaned


class AcceptInvitationForm(BootstrapFormMixin, forms.Form):
    """The employee picks a username and a password that passes the same rules as signup (ACCT-42)."""

    username = forms.CharField(max_length=150)
    password1 = forms.CharField(widget=forms.PasswordInput, label="Password")
    password2 = forms.CharField(widget=forms.PasswordInput, label="Confirm password")

    def __init__(self, *args, invitation=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.invitation = invitation

    def clean_username(self):
        username = validate_username(self.cleaned_data.get("username", ""))
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(f"'{username}' is already taken. Try a different one.")
        return username

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Those passwords don't match. Check both fields.")
        elif p1:
            candidate = User(username=cleaned.get("username", ""), email=getattr(self.invitation, "email", ""))
            try:
                password_validation.validate_password(p1, user=candidate)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned


class TeamMemberForm(BootstrapFormMixin, forms.Form):
    """Owner edits a team member's details and role (ACCT-63). Owners themselves can't be edited here."""

    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    phone_number = forms.CharField(max_length=20, required=False, label="Phone")
    job_title = forms.CharField(max_length=100, required=False)
    role = forms.ModelChoiceField(queryset=Role.objects.none())

    def __init__(self, *args, membership, **kwargs):
        super().__init__(*args, **kwargs)
        self.membership = membership
        self.fields["role"].queryset = (
            Role.objects.filter(Q(organization__isnull=True) | Q(organization=membership.organization)).exclude(slug="owner")
        )
        if not self.is_bound:
            user = membership.user
            profile = getattr(user, "profile", None)
            primary = user.phone_numbers.filter(is_primary=True).first()
            employee = getattr(membership, "employee_profile", None)
            self.initial = {
                "first_name": getattr(profile, "first_name", ""), "last_name": getattr(profile, "last_name", ""),
                "phone_number": primary.number if primary else "", "job_title": getattr(employee, "job_title", ""),
                "role": membership.role_id,
            }

    def clean_phone_number(self):
        raw = self.cleaned_data.get("phone_number", "").strip()
        return _phone_for_form(raw, exclude_user=self.membership.user) if raw else ""

    @transaction.atomic
    def save(self, *, changed_by):
        user = self.membership.user
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.first_name, profile.last_name = self.cleaned_data["first_name"], self.cleaned_data["last_name"]
        profile.save(update_fields=["first_name", "last_name"])

        number = self.cleaned_data.get("phone_number")
        if number and not user.phone_numbers.filter(number=number, is_primary=True).exists():
            existing = user.phone_numbers.filter(number=number).first()
            primary = user.phone_numbers.filter(is_primary=True).first()
            if existing:
                existing.is_primary = True
                existing.save()
            elif primary:
                primary.number = number
                primary.save()
            else:
                PhoneNumber.objects.create(user=user, number=number, is_primary=True)

        employee, _ = EmployeeProfile.objects.get_or_create(membership=self.membership)
        employee.job_title = self.cleaned_data["job_title"]
        employee.save(update_fields=["job_title"])

        services.change_role(self.membership, self.cleaned_data["role"], by=changed_by)
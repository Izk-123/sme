"""
Security pages: devices (ACCT-17), WhatsApp code sign-in (ACCT-18), the staff two-factor console
(ACCT-82) and privacy (ACCT-92). Rules live in devices.py, otp.py, privacy.py.
"""
import base64
import io
import json
import logging
from datetime import date

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from core.audit import client_ip, record
from core.models import AuditAction
from core.permissions import OrganizationMixin, Perm, PermissionRequiredMixin, request_permissions

from . import devices, otp, privacy, throttle
from .forms_security import DeletionRequestForm, OtpCodeForm, OtpRequestForm
from .models import DeletionRequest
from .services import ServiceError

logger = logging.getLogger(__name__)
BACKEND = "accounts.backends.IdentifierBackend"


# =============================================================================
# Devices (ACCT-17)
# =============================================================================

class DeviceListView(LoginRequiredMixin, View):
    template_name = "accounts/devices.html"

    def get(self, request):
        current = request.session.session_key
        rows = devices.active_devices(request.user)
        for device in rows:
            device.is_current = device.session_key == current
        return render(request, self.template_name, {"devices": rows})


class SignOutDeviceView(LoginRequiredMixin, View):
    def post(self, request, pk):
        label = devices.sign_out_device(request.user, pk, current_key=request.session.session_key)
        if label is None:
            messages.error(request, "That device can't be signed out from here.")
        else:
            record(AuditAction.DEVICE_SIGNED_OUT, request=request, target=request.user,
                   summary=f"{request.user.username} signed out a device ({label})")
            messages.success(request, f"Signed out {label}.")
        return redirect("devices")


class SignOutOtherDevicesView(LoginRequiredMixin, View):
    def post(self, request):
        count = devices.sign_out_other_devices(request.user, request.session.session_key)
        if count:
            record(AuditAction.DEVICE_SIGNED_OUT, request=request, target=request.user,
                   summary=f"{request.user.username} signed out {count} other device(s)")
        messages.success(request, f"Signed out {count} other device(s).")
        return redirect("devices")


# =============================================================================
# WhatsApp one-time-code sign-in (ACCT-18)
# =============================================================================

class OtpRequestView(View):
    """Ask for a code. The reply is the same whether or not an account matched."""

    template_name = "accounts/otp_request.html"

    def get(self, request):
        return render(request, self.template_name, {"form": OtpRequestForm()})

    def post(self, request):
        form = OtpRequestForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})
        otp.issue_code(form.cleaned_data["phone_number"], client_ip(request))
        request.session["otp_phone"] = form.cleaned_data["phone_number"]
        messages.info(request, "If that number is confirmed on an account, we sent a 6-digit code on WhatsApp.")
        return redirect("otp_verify")


class OtpVerifyView(View):
    template_name = "accounts/otp_verify.html"
    GENERIC = "That code isn't right or has expired. Ask for a new one."

    def get(self, request):
        if not request.session.get("otp_phone"):
            return redirect("otp_request")
        return render(request, self.template_name, {"form": OtpCodeForm()})

    def post(self, request):
        phone = request.session.get("otp_phone")
        if not phone:
            return redirect("otp_request")
        form = OtpCodeForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})

        if not throttle.allow("otp-verify-ip", client_ip(request) or "unknown", 20, 900):
            form.add_error(None, "Too many attempts. Try again in a few minutes.")
            return render(request, self.template_name, {"form": form})

        user = otp.check_code(phone, form.cleaned_data["code"])
        if user is None:
            form.add_error(None, self.GENERIC)
            return render(request, self.template_name, {"form": form})

        request.session.pop("otp_phone", None)
        login(request, user, backend=BACKEND)          # rotates the session; audit and device rows follow by signal
        return redirect("post_login_router")


# =============================================================================
# Staff two-factor console (ACCT-82)
# =============================================================================

def _safe_next(request):
    target = request.GET.get("next") or request.POST.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return target
    return reverse("admin:index")


def _has_device(user):
    from django_otp import devices_for_user
    return any(True for _ in devices_for_user(user, confirmed=True))


def _qr_data_uri(text):
    """A QR code as an inline image, if the optional `qrcode` package is installed."""
    try:
        import qrcode
    except ImportError:
        return None
    buffer = io.BytesIO()
    qrcode.make(text).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


class StaffTwoFactorVerifyView(LoginRequiredMixin, View):
    """Staff enter the 6-digit app code (or a backup code) to unlock the console."""

    template_name = "accounts/staff_2fa_verify.html"

    def _gate(self, request):
        if not request.user.is_staff:
            return redirect("home")
        if request.user.is_verified():
            return redirect(_safe_next(request))
        if not _has_device(request.user):
            return redirect(f"{reverse('staff_2fa_setup')}?next={_safe_next(request)}")
        return None

    def get(self, request):
        return self._gate(request) or render(request, self.template_name, {"next": _safe_next(request)})

    def post(self, request):
        from django_otp import devices_for_user, login as otp_login

        gated = self._gate(request)
        if gated:
            return gated

        token = (request.POST.get("token") or "").replace(" ", "")
        context = {"next": _safe_next(request)}
        if not throttle.allow("staff-2fa", request.user.pk, 5, 900):
            context["error"] = "Too many attempts. Wait 15 minutes."
            return render(request, self.template_name, context)

        for device in devices_for_user(request.user, confirmed=True):
            if device.verify_token(token):
                otp_login(request, device)
                record(AuditAction.STAFF_2FA, request=request, actor=request.user, target=request.user,
                       summary=f"Staff {request.user.username} passed two-factor")
                return redirect(_safe_next(request))
        context["error"] = "That code isn't right."
        return render(request, self.template_name, context)


class StaffTwoFactorSetupView(LoginRequiredMixin, View):
    """
    FIRST-time setup only: scan the QR (or type the key) in an authenticator app, then confirm with
    a code. Once an account has a confirmed device this page is closed, so someone holding only
    the password can never enrol a device of their own.
    """

    template_name = "accounts/staff_2fa_setup.html"

    def _device(self, request):
        from django_otp.plugins.otp_totp.models import TOTPDevice
        device = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
        return device or TOTPDevice.objects.create(user=request.user, name="default", confirmed=False)

    def _context(self, request, device, error=None):
        return {
            "secret": base64.b32encode(bytes.fromhex(device.key)).decode(),
            "otpauth_url": device.config_url, "qr": _qr_data_uri(device.config_url),
            "next": _safe_next(request), "error": error,
        }

    def _closed(self, request):
        """A redirect if setup isn't allowed for this person right now, else None."""
        if not request.user.is_staff:
            return redirect("home")
        if _has_device(request.user):
            return redirect(f"{reverse('staff_2fa')}?next={_safe_next(request)}")
        return None

    def get(self, request):
        return self._closed(request) or render(request, self.template_name, self._context(request, self._device(request)))

    def post(self, request):
        from django_otp import login as otp_login
        from django_otp.plugins.otp_static.models import StaticDevice, StaticToken

        closed = self._closed(request)
        if closed:
            return closed
        device = self._device(request)
        if not throttle.allow("staff-2fa-setup", request.user.pk, 10, 900):
            return render(request, self.template_name, self._context(request, device, "Too many attempts. Wait 15 minutes."))
        if not device.verify_token((request.POST.get("token") or "").replace(" ", "")):
            return render(request, self.template_name, self._context(request, device, "That code isn't right. Check your phone's clock."))

        device.confirmed = True
        device.save(update_fields=["confirmed"])

        backup = StaticDevice.objects.create(user=request.user, name="backup", confirmed=True)
        codes = [StaticToken.random_token() for _ in range(8)]
        for code in codes:
            backup.token_set.create(token=code)
        request.session["staff_backup_codes"] = codes          # shown once on the next page

        otp_login(request, device)
        record(AuditAction.STAFF_2FA, request=request, actor=request.user, target=request.user,
               summary=f"Staff {request.user.username} set up two-factor")
        return redirect("staff_2fa_backup")


class StaffTwoFactorBackupView(LoginRequiredMixin, View):
    """Shows the 8 backup codes ONCE."""

    def get(self, request):
        codes = request.session.pop("staff_backup_codes", None)
        if not codes:
            return redirect("admin:index")
        return render(request, "accounts/staff_2fa_backup.html", {"codes": codes})


# =============================================================================
# Privacy: export and deletion (ACCT-92)
# =============================================================================

def _privacy_context(request, form=None, pending="lookup"):
    if pending == "lookup":
        pending = DeletionRequest.objects.filter(user=request.user, status="pending").first()
    return {
        "pending": pending,
        "sole_owner_orgs": privacy.sole_owner_businesses(request.user),
        "form": form or DeletionRequestForm(user=request.user),
        "can_export_business": Perm.DATA_EXPORT_ALL in request_permissions(request),
    }


class PrivacyView(LoginRequiredMixin, View):
    template_name = "accounts/privacy.html"

    def get(self, request):
        return render(request, self.template_name, _privacy_context(request))


class PersonalExportView(LoginRequiredMixin, View):
    """Download your own data as JSON."""

    def get(self, request):
        payload = json.dumps(privacy.export_user_data(request.user), indent=2, default=str)
        record(AuditAction.EXPORT, request=request, summary="Exported own account data")
        response = HttpResponse(payload, content_type="application/json")
        response["Content-Disposition"] = f'attachment; filename="chumaflow-account-{request.user.pk}.json"'
        return response


class BusinessExportView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, View):
    """Download the whole business as a ZIP of CSVs (owner)."""

    required_permission = Perm.DATA_EXPORT_ALL

    def get(self, request):
        if not throttle.allow("business-export", request.organization.pk, 3, 3600):
            messages.warning(request, "You exported recently. Try again in an hour.")
            return redirect("privacy")
        data = privacy.export_business_zip(request.organization)
        record(AuditAction.EXPORT, request=request, summary="Exported all business data (ZIP of CSVs)")
        response = HttpResponse(data, content_type="application/zip")
        response["Content-Disposition"] = (
            f'attachment; filename="chumaflow-{request.organization.pk}-{date.today():%Y%m%d}.zip"'
        )
        return response


class RequestDeletionView(LoginRequiredMixin, View):
    def post(self, request):
        form = DeletionRequestForm(request.POST, user=request.user)
        if not form.is_valid():
            return render(request, "accounts/privacy.html", _privacy_context(request, form=form, pending=None))
        if not throttle.allow("delete-confirm", request.user.pk, 5, 3600):
            messages.warning(request, "Please wait before trying again.")
            return redirect("privacy")
        try:
            deletion = privacy.request_deletion(request.user, close_business=form.cleaned_data["close_business"])
        except ServiceError as error:
            messages.error(request, str(error))
        else:
            messages.warning(request, f"Deletion scheduled for {deletion.execute_after:%d %b %Y}. You can cancel until then.")
        return redirect("privacy")


class CancelDeletionView(LoginRequiredMixin, View):
    def post(self, request):
        messages.success(request, "Deletion cancelled." if privacy.cancel_deletion(request.user) else "Nothing to cancel.")
        return redirect("privacy")
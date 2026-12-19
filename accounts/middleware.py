"""
DeviceSessionMiddleware  keeps each device's "last seen" fresh, at most one write per 10 minutes.
StaffConsoleMiddleware   ACCT-82. Every ChumaFlow staff account (is_staff) must pass two-factor
                         before using ANYTHING, and every staff view of a record in the admin is
                         written to the audit log (support access is always logged).
"""
import re
import time
from urllib.parse import quote

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse

from core.audit import record
from core.models import AuditAction

from . import devices


class DeviceSessionMiddleware:
    TOUCH_EVERY = 600     # seconds

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and request.session.session_key:
            now = time.time()
            if now - request.session.get("_device_seen", 0) > self.TOUCH_EVERY:
                request.session["_device_seen"] = now
                devices.touch_device(request, user)
        return self.get_response(request)


class StaffConsoleMiddleware:
    EXEMPT_URL_NAMES = {"staff_2fa", "staff_2fa_setup", "staff_2fa_backup", "login", "logout"}

    def __init__(self, get_response):
        self.get_response = get_response
        if getattr(settings, "STAFF_2FA_REQUIRED", False) and (
            not apps.is_installed("django_otp") or "django_otp.middleware.OTPMiddleware" not in settings.MIDDLEWARE
        ):
            raise ImproperlyConfigured(
                "STAFF_2FA_REQUIRED needs django_otp in INSTALLED_APPS and OTPMiddleware in MIDDLEWARE."
            )
        prefix = "/" + getattr(settings, "ADMIN_URL", "admin/").strip("/") + "/"
        self.record_view = re.compile(rf"^{re.escape(prefix)}\w+/\w+/(?P<pk>[^/]+)/change/$")
        self.model_path = re.compile(rf"^{re.escape(prefix)}(?P<app>\w+)/(?P<model>\w+)/")

    @classmethod
    def _is_exempt(cls, request):
        if request.path.startswith((settings.STATIC_URL, settings.MEDIA_URL)):
            return True
        try:
            return resolve(request.path_info).url_name in cls.EXEMPT_URL_NAMES
        except Resolver404:
            return False

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_staff:
            return self.get_response(request)

        verified = getattr(user, "is_verified", lambda: False)()
        if getattr(settings, "STAFF_2FA_REQUIRED", False) and not verified and not self._is_exempt(request):
            return redirect(f"{reverse('staff_2fa')}?next={quote(request.get_full_path())}")

        response = self.get_response(request)

        # Support access is always logged: opening a record in the admin leaves an audit entry.
        if request.method == "GET" and response.status_code == 200:
            match = self.record_view.match(request.path)
            if match:
                path = self.model_path.match(request.path)
                record(AuditAction.STAFF_VIEW, request=request,
                       summary=f"Staff opened {path['app']}.{path['model']} #{match['pk']}",
                       changes={"path": request.path})
        return response
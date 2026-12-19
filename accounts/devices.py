"""
Signed-in devices (SRS ACCT-17). A device is a live session. Signing one out deletes its
session through the configured session engine, so the other browser or phone is signed out
on its next request. Rows whose session is gone are cleaned up when the list is shown.
"""
from importlib import import_module

from django.conf import settings
from django.utils import timezone

from core.audit import client_ip

from .models import UserDevice

_BROWSERS = [("Edge", "Edg/"), ("Opera", "OPR/"), ("Firefox", "Firefox/"), ("Chrome", "Chrome/"), ("Safari", "Safari/")]
_SYSTEMS = [("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Mac", "Mac OS X"), ("Linux", "Linux")]


def _store(session_key):
    return import_module(settings.SESSION_ENGINE).SessionStore(session_key=session_key)


def describe_agent(user_agent):
    """'Chrome on Android'. Order matters: Edge and Chrome both contain 'Chrome'."""
    ua = user_agent or ""
    browser = next((name for name, marker in _BROWSERS if marker in ua), "Browser")
    system = next((name for name, marker in _SYSTEMS if marker in ua), "device")
    return f"{browser} on {system}"[:120]


def register_device(request, user):
    """Record (or refresh) the device for the current session."""
    session = request.session
    if session.session_key is None:
        session.save()
    return UserDevice.objects.update_or_create(
        session_key=session.session_key,
        defaults={
            "user": user, "label": describe_agent(request.META.get("HTTP_USER_AGENT", "")),
            "ip_address": client_ip(request), "last_seen_at": timezone.now(),
        },
    )[0]


def touch_device(request, user):
    """Refresh last-seen. Sessions that began before this feature get a row on first touch."""
    key = request.session.session_key
    if not key:
        return
    updated = UserDevice.objects.filter(session_key=key, user=user).update(
        last_seen_at=timezone.now(), ip_address=client_ip(request),
    )
    if not updated:
        register_device(request, user)


def forget_device(request):
    key = request.session.session_key
    if key:
        UserDevice.objects.filter(session_key=key).delete()


def active_devices(user):
    """The user's devices whose session still exists (stale rows are removed)."""
    alive = []
    for device in user.devices.all():
        if _store(device.session_key).exists(device.session_key):
            alive.append(device)
        else:
            device.delete()
    return alive


def sign_out_device(user, pk, *, current_key):
    """Sign out one OTHER device. Returns its label, or None if it isn't theirs or is this session."""
    device = user.devices.filter(pk=pk).exclude(session_key=current_key).first()
    if device is None:
        return None
    _store(device.session_key).delete()
    device.delete()
    return device.label


def sign_out_other_devices(user, keep_key):
    count = 0
    for device in user.devices.exclude(session_key=keep_key):
        _store(device.session_key).delete()
        device.delete()
        count += 1
    return count


def sign_out_all_devices(user):
    """After a password reset and when an account is anonymised."""
    return sign_out_other_devices(user, keep_key=None)
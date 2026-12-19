"""
WhatsApp one-time-code sign-in (SRS ACCT-18).
  * Only a VERIFIED phone can sign in this way (a verified number belongs to one account).
  * The reply is always the same, whether or not the number matches an account.
  * 6 digits, valid OTP_TTL_SECONDS (default 10 minutes), 5 tries, then the code dies.
  * Codes are kept only as a keyed hash, in the cache (Redis), never in the database.
  * Limits: 3 requests per number per 15 minutes, 10 per address per hour.
"""
import hashlib
import secrets
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils.crypto import constant_time_compare, salted_hmac

from . import throttle
from .models import PhoneNumber
from .phones import phone_variants, to_e164
from .verification import send_login_code

MAX_TRIES = 5


def _ttl():
    return int(getattr(settings, "OTP_TTL_SECONDS", 600))


def _key(e164):
    return f"otp:{hashlib.sha256(e164.encode()).hexdigest()[:32]}"


def _hash(e164, code):
    return salted_hmac("accounts.otp", f"{e164}:{code}").hexdigest()


def issue_code(raw_number, ip):
    """Send a code if the number belongs to an account with that number VERIFIED. Never reveals which."""
    e164 = to_e164(raw_number)
    if e164 is None:
        return
    if not (throttle.allow("otp-phone", e164, 3, 900) and throttle.allow("otp-ip", ip or "unknown", 10, 3600)):
        return
    phone = (
        PhoneNumber.objects.filter(number__in=phone_variants(e164), is_verified=True).select_related("user").first()
    )
    if phone is None or not phone.user.is_active:
        return

    code = f"{secrets.randbelow(10 ** 6):06d}"
    cache.set(
        _key(e164),
        {"hash": _hash(e164, code), "user_id": phone.user_id, "tries": 0, "expires": time.time() + _ttl()},
        timeout=_ttl(),
    )
    send_login_code(phone, code)


def check_code(raw_number, code):
    """The user for a correct, unexpired code, else None. Wrong tries are counted; too many kill the code."""
    e164 = to_e164(raw_number)
    data = cache.get(_key(e164)) if e164 else None
    if not data:
        return None

    data["tries"] += 1
    remaining = int(data["expires"] - time.time())
    if data["tries"] > MAX_TRIES or remaining <= 0:
        cache.delete(_key(e164))
        return None
    if not constant_time_compare(data["hash"], _hash(e164, (code or "").strip())):
        cache.set(_key(e164), data, timeout=remaining)      # keep the ORIGINAL expiry
        return None

    cache.delete(_key(e164))                                  # single use
    return get_user_model().objects.filter(pk=data["user_id"], is_active=True).first()
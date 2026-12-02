"""
Cache-based rate limits (SRS ACCT-13). Redis in production, so every worker shares counters.

  * Sign-in: 5 failures per identifier and 30 per address in 15 minutes (settings override).
  * allow(): a generic counter for resends, signups and reset requests.
Fixed windows: a counter starts at the first hit and expires `window` seconds later.
"""
import hashlib
import time

from django.conf import settings
from django.core.cache import cache

from .email_normalization import normalize_email
from .phones import to_e164


def _cfg(name, default):
    return getattr(settings, name, default)


def _key(scope, ident):
    return f"throttle:{scope}:{hashlib.sha256(str(ident).encode()).hexdigest()[:32]}"


def _count(scope, ident):
    return cache.get(_key(scope, ident), 0)


def _wait(scope, ident, window):
    """Seconds until this counter's window ends."""
    started = cache.get(_key(scope, ident) + ":t")
    if started is None:
        return 1
    return max(int(window - (time.time() - started)) + 1, 1)


def _hit(scope, ident, window):
    key = _key(scope, ident)
    if cache.add(key, 1, timeout=window):                     # first hit starts the window
        cache.set(key + ":t", time.time(), timeout=window)
        return 1
    try:
        return cache.incr(key)
    except ValueError:                                        # expired between the two calls
        cache.set(key, 1, timeout=window)
        cache.set(key + ":t", time.time(), timeout=window)
        return 1


def allow(scope, ident, limit, window):
    """Count one action and say whether it is still within `limit` per `window` seconds."""
    return _hit(scope, ident, window) <= limit


# ---- Sign-in -----------------------------------------------------------------

def canonical(identifier):
    """Same person, same counter: '0881234567' and '+265881234567' share one bucket."""
    identifier = (identifier or "").strip()
    if "@" in identifier:
        return normalize_email(identifier)
    return to_e164(identifier) or identifier.lower()


def login_blocked_for(identifier, ip):
    """Seconds the caller must wait, or 0 when sign-in is allowed."""
    window = _cfg("LOGIN_WINDOW_SECONDS", 900)
    ident = canonical(identifier)
    waits = []
    if _count("login-id", ident) >= _cfg("LOGIN_MAX_ATTEMPTS_IDENTIFIER", 5):
        waits.append(_wait("login-id", ident, window))
    if ip and _count("login-ip", ip) >= _cfg("LOGIN_MAX_ATTEMPTS_IP", 30):
        waits.append(_wait("login-ip", ip, window))
    return max(waits, default=0)


def login_failed(identifier, ip):
    window = _cfg("LOGIN_WINDOW_SECONDS", 900)
    _hit("login-id", canonical(identifier), window)
    if ip:
        _hit("login-ip", ip, window)


def login_succeeded(identifier):
    """A success resets the identifier counter (the address counter keeps running)."""
    key = _key("login-id", canonical(identifier))
    cache.delete_many([key, key + ":t"])
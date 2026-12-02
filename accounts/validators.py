"""Username rules (SRS ACCT-05). Pure functions: no models imported, so models can use them."""
import re

from django.core.exceptions import ValidationError

USERNAME_MIN, USERNAME_MAX = 3, 30

_ALLOWED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PHONE_LIKE = re.compile(r"^\+?[\d\s\-().]+$")     # digits and phone punctuation only

# Names that would confuse people, support, or our own URLs.
RESERVED_USERNAMES = frozenset({
    "admin", "administrator", "root", "support", "help", "staff", "system", "owner",
    "chumaflow", "pritech", "api", "login", "logout", "signup", "null", "undefined",
    "postmaster", "webmaster", "noreply", "no-reply",
})


def validate_username(value):
    """Return the cleaned username or raise ValidationError. Uniqueness is checked elsewhere."""
    value = (value or "").strip()
    if not USERNAME_MIN <= len(value) <= USERNAME_MAX:
        raise ValidationError(f"Use {USERNAME_MIN} to {USERNAME_MAX} characters for your username.")
    if "@" in value:
        raise ValidationError("A username can't look like an email address.")
    if _PHONE_LIKE.match(value):
        raise ValidationError("A username can't look like a phone number. Add some letters.")
    if not _ALLOWED.match(value):
        raise ValidationError("Use only letters, numbers, dots, dashes and underscores.")
    if value.lower() in RESERVED_USERNAMES:
        raise ValidationError("That username is reserved. Choose another.")
    return value
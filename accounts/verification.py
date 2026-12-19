"""
Contact verification (SRS ACCT-20 to 26): signed links by email or WhatsApp, plus the other
WhatsApp messages (reset link, sign-in code).

A token carries the user, the channel and what it proves:
  * email    -> the canonical email it was sent to (an old link dies if the address changes)
  * whatsapp -> the exact phone number it was sent to (proves that number, never the email)
Legacy tokens (no channel) prove nothing specific. Sends never raise: a failed send must not
break signup. Throttling is done by the callers.
"""
import logging
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core import signing
from django.core.mail import send_mail
from django.urls import reverse

from .email_normalization import normalize_email
from .phones import to_e164, to_whatsapp

logger = logging.getLogger(__name__)

SIGNING_SALT = "accounts.contact-verification"
VERIFICATION_MAX_AGE = 60 * 60 * 24 * 3          # 3 days (ACCT-20)

CHANNEL_EMAIL = "email"
CHANNEL_WHATSAPP = "whatsapp"
CHANNEL_CHOICES = ((CHANNEL_EMAIL, "Email"), (CHANNEL_WHATSAPP, "WhatsApp"))

WHATSAPP_API_VERSION = getattr(settings, "WHATSAPP_API_VERSION", "v23.0")
WHATSAPP_API_TIMEOUT = 10
TEMPLATE_LANGUAGE = getattr(settings, "WHATSAPP_VERIFICATION_TEMPLATE_LANG", "en_US")


# =============================================================================
# Tokens
# =============================================================================

@dataclass(frozen=True)
class VerificationToken:
    user_id: int
    channel: str | None
    phone: str | None = None      # E.164, WhatsApp tokens
    email: str | None = None      # canonical, email tokens


def make_verification_token(user, channel=CHANNEL_EMAIL, phone=None):
    payload = {"user_id": user.pk, "channel": channel}
    if channel == CHANNEL_EMAIL:
        payload["email"] = user.email_normalized or normalize_email(user.email)
    elif channel == CHANNEL_WHATSAPP and phone:
        payload["phone"] = phone
    return signing.dumps(payload, salt=SIGNING_SALT)


def read_token(token, max_age=VERIFICATION_MAX_AGE):
    """Return a VerificationToken. Raises signing.SignatureExpired / signing.BadSignature."""
    data = signing.loads(token, salt=SIGNING_SALT, max_age=max_age)
    return VerificationToken(data["user_id"], data.get("channel"), data.get("phone"), data.get("email"))


def verify_token(token, max_age=VERIFICATION_MAX_AGE):
    """Old shape, kept for callers that only need (user_id, channel)."""
    data = read_token(token, max_age)
    return data.user_id, data.channel


def _absolute(url_name, **kwargs):
    # BASE_URL, not the request host: there is no request for WhatsApp sends and the host
    # behind a proxy would be internal.
    return f"{getattr(settings, 'BASE_URL', '').rstrip('/')}{reverse(url_name, kwargs=kwargs)}"


def verification_url(user, channel, phone=None):
    return _absolute("verify_email", token=make_verification_token(user, channel, phone))


def normalize_malawi_phone(raw):
    """LEGACY (organizations, core onboarding): '265...' without the plus. New code: phones.to_e164."""
    return to_whatsapp(raw)


# =============================================================================
# Email
# =============================================================================

def send_verification_email(user):
    if not user.email:
        return False
    url = verification_url(user, CHANNEL_EMAIL)
    try:
        send_mail(
            subject="Confirm your ChumaFlow account",
            message=(
                f"Hi {user.username},\n\nConfirm this is your email address by opening this link:\n{url}\n\n"
                "This link expires in 3 days. If you didn't create this account, ignore this email.\n"
            ),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
            recipient_list=[user.email], fail_silently=False,
        )
        return True
    except Exception:
        logger.exception("Failed to send verification email to user %s", user.pk)
        return False


def send_reset_email(user, url):
    try:
        send_mail(
            subject="Reset your ChumaFlow password",
            message=f"Hi {user.username},\n\nChoose a new password here:\n{url}\n\n"
                    "The link works for 3 days. If you didn't ask for this, ignore this email.\n",
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
            recipient_list=[user.email], fail_silently=False,
        )
        return True
    except Exception:
        logger.exception("Failed to send reset email to user %s", user.pk)
        return False


# =============================================================================
# WhatsApp (Meta Cloud API)
# =============================================================================
# Meta only allows free text inside a 24-hour window. A first contact needs an approved
# template with one body parameter, so we try the template first and fall back to plain text.

def _post(phone_number_id, access_token, payload):
    url = f"https://graph.facebook.com/{WHATSAPP_API_VERSION}/{phone_number_id}/messages"
    try:
        response = requests.post(
            url, json=payload, timeout=WHATSAPP_API_TIMEOUT,
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        )
    except requests.RequestException:
        logger.exception("WhatsApp HTTP call failed")
        return None, None
    if response.status_code < 400:
        return response, None
    try:
        return response, response.json().get("error", {}).get("code")
    except ValueError:
        return response, None


def _send_whatsapp(to, param, *, text, template_name, button_param=None):
    """`param` is the one template body parameter (a link or a code). Falls back to plain text."""
    phone_number_id = getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", None)
    access_token = getattr(settings, "WHATSAPP_ACCESS_TOKEN", None)
    if not (phone_number_id and access_token):
        logger.warning("WhatsApp send skipped: WHATSAPP_* credentials are not configured.")
        return False

    if template_name:
        components = [{"type": "body", "parameters": [{"type": "text", "text": param}]}]
        if button_param:                      # Meta authentication templates need the code on a copy button too
            components.append({"type": "button", "sub_type": "url", "index": "0",
                               "parameters": [{"type": "text", "text": button_param}]})
        response, _ = _post(phone_number_id, access_token, {
            "messaging_product": "whatsapp", "to": to, "type": "template",
            "template": {"name": template_name, "language": {"code": TEMPLATE_LANGUAGE}, "components": components},
        })
        if response is not None and response.status_code < 400:
            return True

    response, code = _post(phone_number_id, access_token, {
        "messaging_product": "whatsapp", "to": to, "type": "text", "text": {"preview_url": False, "body": text},
    })
    if response is not None and response.status_code < 400:
        return True
    # Log the status and Meta's code only: the body can contain phone numbers.
    logger.warning("WhatsApp send failed: HTTP %s, Meta code %s", getattr(response, "status_code", None), code)
    return False


def send_verification_whatsapp(user, phone=None):
    """Send the link to `phone` (a PhoneNumber), or the primary number."""
    phone = phone or user.phone_numbers.filter(is_primary=True).first()
    if phone is None:
        return False
    e164 = to_e164(phone.number)
    if e164 is None:
        logger.warning("User %s has an invalid phone number; WhatsApp verification skipped.", user.pk)
        return False
    url = verification_url(user, CHANNEL_WHATSAPP, phone=e164)
    return _send_whatsapp(
        to_whatsapp(e164), url,
        text=f"ChumaFlow: confirm your phone by opening this link:\n{url}\n\nExpires in 3 days.",
        template_name=getattr(settings, "WHATSAPP_VERIFICATION_TEMPLATE_NAME", ""),
    )


def send_reset_whatsapp(phone, url):
    return _send_whatsapp(
        to_whatsapp(phone.number), url,
        text=f"ChumaFlow: choose a new password here:\n{url}\n\nExpires in 3 days.",
        template_name=getattr(settings, "WHATSAPP_RESET_TEMPLATE_NAME", ""),
    )


def send_login_code(phone, code):
    """The one-time sign-in code (ACCT-18)."""
    return _send_whatsapp(
        to_whatsapp(phone.number), code,
        text=f"ChumaFlow: your sign-in code is {code}. It expires in 10 minutes. Never share it.",
        template_name=getattr(settings, "WHATSAPP_OTP_TEMPLATE_NAME", ""),
        button_param=code if getattr(settings, "WHATSAPP_OTP_TEMPLATE_COPY_BUTTON", False) else None,
    )


def send_verification(user, channel, phone=None):
    """Route to the right sender. Returns True/False; never raises."""
    if channel == CHANNEL_EMAIL:
        return send_verification_email(user)
    if channel == CHANNEL_WHATSAPP:
        return send_verification_whatsapp(user, phone)
    logger.warning("Unknown verification channel %r for user %s", channel, user.pk)
    return False
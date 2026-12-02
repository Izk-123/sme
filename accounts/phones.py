"""
Malawi phone numbers (SRS ACCT-06, ACCT-91). One stored form: E.164 with a plus,
"+265881234567". Accepts 0881234567, 881234567, 265881234567, +265 88 123 4567.
"""
import re

COUNTRY_CODE = "265"


def to_e164(raw):
    """'+265881234567', or None if this isn't a Malawi mobile number."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith(COUNTRY_CODE):
        digits = digits[len(COUNTRY_CODE):]
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 9 or digits[0] not in "89":
        return None
    return f"+{COUNTRY_CODE}{digits}"


def to_whatsapp(raw):
    """'265881234567' (E.164 without the plus), the form the WhatsApp Cloud API expects."""
    e164 = to_e164(raw)
    return e164[1:] if e164 else None


def phone_variants(raw):
    """
    Every form a number may be stored in. Lookups use this until
    `manage.py accounts_data_check --apply` has normalised the old rows.
    """
    raw = (raw or "").strip()
    e164 = to_e164(raw)
    if not e164:
        return {raw} - {""}
    local = e164[4:]
    return {e164, e164[1:], f"0{local}", local, raw} - {""}
# core/templatetags/money.py
"""
Money formatting for templates.

Two bugs in the previous version:

  1. It printed the currency *code* (MWK) instead of the local symbol
     (MK), so pages read "MWK21,957" instead of "MK21,957".
  2. The comment said "round half up", but Decimal.quantize() without
     an explicit rounding argument uses ROUND_HALF_EVEN (banker's
     rounding), so 2.5 → 2 and 3.5 → 4. That is surprising for shop
     totals and visibly wrong when a customer adds up prices by hand.

Both are fixed below. The module is loaded as a builtin in
settings.TEMPLATES, so every template can use either:

    {% money amount %}          {# tag, reads org currency from context #}
    {{ amount|money }}          {# filter, defaults to MWK #}
    {{ amount|money:"2" }}      {# filter, two decimals #}

The tag form (takes_context=True) is preferred because it respects
Organization.currency. The filter is provided for places that do not
have a context (e.g. a model method's __str__).
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django import template

register = template.Library()


# Currency code → human-readable symbol.
# Add entries as new markets come online.
SYMBOLS = {
    "MWK": "MK",
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
    "ZAR": "R",
}

DEFAULT_CURRENCY = "MWK"


# =============================================================================
# Internal helpers
# =============================================================================

def _coerce_decimal(amount) -> Decimal:
    """
    Turn anything template-shaped (None, str, int, float, Decimal)
    into a Decimal. Returns 0 for unparseable input so a template
    typo produces "MK0" rather than a 500.
    """
    if amount is None or amount == "":
        return Decimal("0")
    if isinstance(amount, Decimal):
        return amount
    if isinstance(amount, (int, float)):
        return Decimal(str(amount))
    try:
        # Tolerate "1,234.56" from a template that printed a formatted value.
        return Decimal(str(amount).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _format(amount, symbol: str, decimals: int | None) -> str:
    """
    Render `amount` with `symbol`, separated thousands, and explicit
    half-up rounding.

    Default decimals: 0 for kwacha (customers do not care about
    tambala), 2 for other currencies (where cents matter).
    """
    value = _coerce_decimal(amount)
    if decimals is None:
        decimals = 0 if symbol == "MK" else 2
    quant = Decimal(10) ** -decimals
    rounded = value.quantize(quant, rounding=ROUND_HALF_UP)
    return f"{symbol}{rounded:,.{decimals}f}"


def _org_currency(context) -> tuple[str, str]:
    """
    Read Organization.currency from the template context.

    The middleware puts request.organization in every request, and the
    default Django context processor exposes `request`. So this works
    without any extra context wiring.
    """
    request = context.get("request") if context else None
    org = getattr(request, "organization", None) if request else None
    code = (getattr(org, "currency", None) or DEFAULT_CURRENCY).upper()
    return code, SYMBOLS.get(code, code)


# =============================================================================
# Template tag — preferred, respects organization currency
# =============================================================================

@register.simple_tag(takes_context=True, name="money")
def money_tag(context, amount, decimals=None):
    """
    {% money 21957 %}            → MK21,957
    {% money 21957 "2" %}        → MK21,957.00
    """
    _, symbol = _org_currency(context)
    if decimals is not None:
        try:
            decimals = int(decimals)
        except (TypeError, ValueError):
            decimals = None
    return _format(amount, symbol, decimals)


# =============================================================================
# Filter — fallback for places without a context
# =============================================================================

@register.filter(name="money")
def money_filter(amount, decimals=None):
    """
    {{ 21957|money }}            → MK21,957
    {{ 21957|money:"2" }}        → MK21,957.00

    Defaults to MWK because a filter has no context to read.
    """
    symbol = SYMBOLS.get(DEFAULT_CURRENCY, DEFAULT_CURRENCY)
    if decimals is not None:
        try:
            decimals = int(decimals)
        except (TypeError, ValueError):
            decimals = None
    return _format(amount, symbol, decimals)
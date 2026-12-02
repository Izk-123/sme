"""
Template context processors. These run on EVERY rendered page, so keep them cheap.
"""
from django.db.models import F

from .permissions import request_permissions

LOW_STOCK_LIMIT = 5


def permissions_processor(request):
    """
    {'role_perms': frozenset of permission names} for the current user, so templates can write:

        {% if "sales.record" in role_perms %} ... {% endif %}

    No query: the role is already on request.membership.
    """
    return {"role_perms": request_permissions(request)}


def low_stock_processor(request):
    """
    {'low_stock_count': int, 'low_stock_products': list of at most 5}.

      * Services never count (no stock).
      * HTMX fragments skip the queries (boosted navigations are full pages and keep them).
      * Fewer than LOW_STOCK_LIMIT low products: the slice IS the count, so no COUNT query.
    """
    empty = {"low_stock_count": 0, "low_stock_products": []}

    org = getattr(request, "organization", None)
    if not org:
        return empty
    if request.headers.get("HX-Request") and not request.headers.get("HX-Boosted"):
        return empty

    qs = (
        org.products
        .filter(stock_quantity__lte=F("low_stock_threshold"))
        .exclude(product_type="service")
        .order_by("stock_quantity")
    )
    items = list(qs[:LOW_STOCK_LIMIT])
    count = len(items) if len(items) < LOW_STOCK_LIMIT else qs.count()
    return {"low_stock_count": count, "low_stock_products": items}
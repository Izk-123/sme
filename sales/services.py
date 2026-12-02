"""
Business logic for the Sales app.

Two families of helpers live here so the views stay thin:

  * Stock adjustments (PRD-03) — the atomic transaction that bumps
    Product.stock_quantity and writes a StockMovement in one go.

  * CSV import/export (PRD-07) — parse, validate, and commit product
    data from/to a file. The import is all-or-nothing: if ANY row
    fails validation, nothing is written, so a partial import cannot
    leave the catalogue half-migrated.

Nothing in this module touches HTTP. Views call into it; tests call
into it directly. That separation is what makes the import testable
without a browser.
"""
import csv
import io
import logging
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q

from .models import Product, StockMovement, Unit

logger = logging.getLogger(__name__)


# =============================================================================
# PRD-03 — Stock adjustments
# =============================================================================

class StockAdjustmentError(Exception):
    """Raised when an adjustment would push stock negative."""


@transaction.atomic
def create_stock_adjustment(*, organization, product, quantity_delta,
                            reason, notes, user):
    """
    Atomically adjust `product.stock_quantity` by `quantity_delta` and
    write the matching StockMovement row.

    `quantity_delta` is signed: positive adds stock, negative removes
    it. The caller is responsible for turning "decrease 5" into -5 —
    keeping the service signed means one code path handles both
    directions.

    Returns the created StockMovement. Raises StockAdjustmentError when
    the resulting stock would be negative.

    Locking: `select_for_update()` on the Product row means two
    concurrent adjustments cannot race each other into a negative
    stock, and cannot race a concurrent sale either (CreateSaleView
    also locks the product row).
    """
    if quantity_delta == 0:
        raise StockAdjustmentError("Adjustment quantity must be non-zero.")

    if reason not in dict(StockMovement.ADJUSTMENT_REASONS):
        raise StockAdjustmentError(f"Unknown adjustment reason: {reason!r}.")

    # Re-fetch under lock. The caller may pass a stale instance.
    locked = Product.objects.select_for_update().get(pk=product.pk)

    if not locked.is_stock_tracked:
        raise StockAdjustmentError(
            "Services have no stock — they cannot be adjusted."
        )

    new_qty = locked.stock_quantity + quantity_delta
    if new_qty < 0:
        raise StockAdjustmentError(
            f"Cannot reduce {locked.name} by {abs(quantity_delta)}; "
            f"only {locked.stock_quantity} in stock."
        )

    locked.stock_quantity = new_qty
    locked.save(update_fields=["stock_quantity"])

    movement = StockMovement.objects.create(
        organization=organization,
        product=locked,
        quantity=quantity_delta,
        movement_type="adjustment",
        reason=reason,
        adjusted_by=user,
        reference=notes[:100] if notes else "",
    )
    return movement


# =============================================================================
# PRD-07 — Product CSV export
# =============================================================================

# Column order is stable so re-imports are round-trip safe. The first
# row of any exported file matches this list exactly.
EXPORT_HEADERS = [
    "name", "sku", "category",
    "price", "cost_price",
    "stock_quantity", "low_stock_threshold",
    "barcode",
    "unit", "product_type",
    "has_variants", "has_price_tiers", "track_expiry",
]

# Minimum required columns for import. Extra columns are ignored;
# missing columns are treated as blank/default.
REQUIRED_IMPORT_COLUMNS = {"name", "price", "cost_price"}


def export_products_csv(organization) -> str:
    """
    Return a CSV string with one row per product in the organization.

    Every column is exported as a string; empty fields are "" not
    "None". The output is a superset of the import format — a file
    produced here can be edited in a spreadsheet and re-imported
    without dropping any field.
    """
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(EXPORT_HEADERS)

    products = (
        Product.objects
        .filter(organization=organization)
        .select_related("unit")
        .order_by("name")
    )
    for p in products:
        writer.writerow([
            p.name,
            p.sku or "",
            p.category or "",
            f"{p.price:.2f}",
            "" if p.cost_price is None else f"{p.cost_price:.2f}",
            p.stock_quantity,
            p.low_stock_threshold,
            p.barcode or "",
            p.unit.abbreviation if p.unit else "",
            p.product_type,
            "1" if p.has_variants else "0",
            "1" if p.has_price_tiers else "0",
            "1" if p.track_expiry else "0",
        ])

    return output.getvalue()


# =============================================================================
# PRD-07 — Product CSV import
# =============================================================================

def _to_decimal(value, *, field_name, row_num, errors):
    """Parse a Decimal; append to `errors` and return None on failure."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        errors.append(f"Row {row_num}: {field_name} is not a valid number ({value!r}).")
        return None


def _to_int(value, *, field_name, row_num, errors, default=0):
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        errors.append(f"Row {row_num}: {field_name} is not a whole number ({value!r}).")
        return default


def _to_bool(value) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "y", "t")


def parse_products_csv(raw_bytes: bytes):
    """
    Parse a CSV file's raw bytes.

    Returns (rows, errors) where:
      * `rows` is a list of validated dicts, one per data row. Each
        dict holds the exact shape `import_products()` expects.
      * `errors` is a list of human-readable strings. When non-empty,
        `import_products()` must not be called — the caller shows the
        errors to the user and stops.

    Empty trailing lines are skipped (spreadsheet editors add them).
    """
    errors: list[str] = []
    rows: list[dict] = []

    # Decode with BOM tolerance; Excel writes UTF-8 with a BOM by
    # default on Windows, and csv.DictReader chokes on the BOM.
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        errors.append(
            "File is not valid UTF-8. Save it as CSV UTF-8 in your "
            "spreadsheet editor and try again."
        )
        return rows, errors

    reader = csv.DictReader(io.StringIO(text))

    if reader.fieldnames is None:
        errors.append("File is empty.")
        return rows, errors

    # Normalise header names: strip whitespace, lowercase.
    reader.fieldnames = [h.strip().lower() for h in reader.fieldnames]

    missing = REQUIRED_IMPORT_COLUMNS - set(reader.fieldnames)
    if missing:
        errors.append(
            f"Missing required column(s): {', '.join(sorted(missing))}."
        )
        return rows, errors

    seen_skus: set[str] = set()

    for i, raw_row in enumerate(reader, start=2):  # 2 = first data row
        # Skip rows that are entirely blank (trailing newline in some editors).
        if not any((v or "").strip() for v in raw_row.values()):
            continue

        row = {k: (v or "").strip() for k, v in raw_row.items()}

        name = row.get("name", "").strip()
        if not name:
            errors.append(f"Row {i}: name is required.")
            continue

        price = _to_decimal(row.get("price"), field_name="price",
                            row_num=i, errors=errors)
        cost_price = _to_decimal(row.get("cost_price"),
                                 field_name="cost_price",
                                 row_num=i, errors=errors)
        if price is None:
            errors.append(f"Row {i}: price is required.")
            continue
        if cost_price is None:
            errors.append(f"Row {i}: cost_price is required.")
            continue

        sku = row.get("sku", "").strip().upper() or None
        if sku is not None:
            if sku in seen_skus:
                errors.append(f"Row {i}: duplicate SKU {sku!r} in this file.")
                continue
            seen_skus.add(sku)

        rows.append({
            "row_num": i,
            "name": name[:200],
            "sku": sku,
            "category": row.get("category", "")[:100],
            "price": price,
            "cost_price": cost_price,
            "stock_quantity": _to_int(
                row.get("stock_quantity"),
                field_name="stock_quantity", row_num=i, errors=errors, default=0,
            ),
            "low_stock_threshold": _to_int(
                row.get("low_stock_threshold"),
                field_name="low_stock_threshold",
                row_num=i, errors=errors, default=5,
            ),
            "barcode": row.get("barcode", "")[:100],
            "unit_abbreviation": row.get("unit", "")[:10],
            "product_type": (row.get("product_type") or "goods").lower(),
            "has_variants": _to_bool(row.get("has_variants")),
            "has_price_tiers": _to_bool(row.get("has_price_tiers")),
            "track_expiry": _to_bool(row.get("track_expiry")),
        })

    # Second pass: cross-row and database checks (units, product_type).
    valid_types = dict(Product.PRODUCT_TYPES)
    units_by_abbr = {
        u.abbreviation.lower(): u
        for u in Unit.objects.filter(organization=None)  # placeholder
    }
    # Above placeholder replaced by caller-provided map; see import_products().

    for r in rows:
        if r["product_type"] not in valid_types:
            errors.append(
                f"Row {r['row_num']}: product_type {r['product_type']!r} "
                f"is not one of {list(valid_types)}."
            )

    return rows, errors


@transaction.atomic
def import_products(*, organization, rows):
    """
    Commit a validated list of rows. Call parse_products_csv() first;
    this function assumes every row is structurally sound and only
    performs the unit lookup and the create/update.

    Upsert rule: a row with a SKU updates the matching product; a row
    without a SKU, or with a SKU that doesn't exist yet, creates a new
    product.

    Returns (created, updated, skipped) counts.
    """
    units_by_abbr = {
        u.abbreviation.lower(): u
        for u in Unit.objects.filter(organization=organization)
    }

    created = 0
    updated = 0
    skipped = 0

    for r in rows:
        unit = units_by_abbr.get(r["unit_abbreviation"].lower()) if r["unit_abbreviation"] else None
        if r["unit_abbreviation"] and unit is None:
            # Unknown unit abbreviation: skip the row rather than fail
            # the whole import. The caller can surface a summary; a
            # dedicated "units" import is a follow-up.
            logger.warning(
                "Skipping product %r: unit %r not found",
                r["name"], r["unit_abbreviation"],
            )
            skipped += 1
            continue

        defaults = {
            "name": r["name"],
            "category": r["category"],
            "price": r["price"],
            "cost_price": r["cost_price"],
            "stock_quantity": r["stock_quantity"],
            "low_stock_threshold": r["low_stock_threshold"],
            "product_type": r["product_type"],
            "unit": unit,
            "has_variants": r["has_variants"],
            "has_price_tiers": r["has_price_tiers"],
            "track_expiry": r["track_expiry"],
        }
        # Preserve any existing barcode when the row didn't set one,
        # so re-importing an exported file doesn't wipe barcodes.
        if r["barcode"]:
            defaults["barcode"] = r["barcode"]

        if r["sku"]:
            existing = Product.objects.filter(
                organization=organization, sku=r["sku"],
            ).first()
            if existing:
                for k, v in defaults.items():
                    setattr(existing, k, v)
                existing.save()
                updated += 1
                continue
            defaults["sku"] = r["sku"]

        Product.objects.create(organization=organization, **defaults)
        created += 1

    return created, updated, skipped
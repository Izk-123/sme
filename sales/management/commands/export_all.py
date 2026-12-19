"""
`manage.py export_all`: every record of a business as a ZIP of CSV files (SRS PRD-07 and §12.2:
"export it at any time").

    python manage.py export_all --org=1 --output=backup.zip
    python manage.py export_all --all --output=all.zip      # every business, one folder each

Also used by accounts.privacy.export_business_zip() for the owner's "Download all my data" button.

Rules:
  * Voided expenses ARE included (with is_void / void_reason): history is never hidden.
  * Text that a spreadsheet would run as a formula (starts with = + - @ tab or newline) is written
    with a leading apostrophe (SDD §6). Numbers are never touched.
  * CSVs are UTF-8 with a BOM so Excel opens them correctly.
  * Rows are streamed in chunks, so a large business does not fill memory.
  * Personal contact details and identity documents of staff are NOT included; they belong to the
    person and are exported through their own "Download my data" button.
"""
import csv
import io
import zipfile
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts.models import (
    AttendanceRecord, EmployeeRequest, ExpenseRequest, Membership, Task,
)
from customers.models import Customer, Payment as CustomerPayment, PaymentAllocation
from expenses.models import Expense, ExpenseCategory
from organizations.models import Organization
from sales.models import (
    Product, ProductionRecord, Recipe, RecipeItem, Sale, SaleItem, StockMovement, Unit,
)
from subscriptions.models import Invoice
from suppliers.models import Supplier, SupplierPayment

CHUNK = 2000
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _cell(value):
    """One CSV cell: blanks for None, 1/0 for booleans, ISO for dates, formula-safe text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return 1 if value else 0
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _write_csv(zf, path, headers, rows):
    """Stream `rows` (any iterable of tuples) into one CSV inside the ZIP."""
    with zf.open(path, "w") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        writer = csv.writer(text)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([_cell(v) for v in row])
        text.flush()
        text.detach()          # leave `raw` for the with-block to close


def _name(profile_holder):
    """Display name for a user's profile, or ''."""
    profile = getattr(profile_holder, "profile", None)
    return profile.display_name if profile else ""


class Command(BaseCommand):
    help = "Export all data for one or more businesses to a ZIP of CSVs."

    def add_arguments(self, parser):
        parser.add_argument("--org", type=int, help="Organization id to export.")
        parser.add_argument("--all", action="store_true", help="Export every organization into subfolders.")
        parser.add_argument("--output", required=True, help="Path to the output ZIP file.")

    def handle(self, *args, org=None, all=False, output, **options):
        if not org and not all:
            raise CommandError("Pass --org=<id> or --all.")

        orgs = Organization.objects.all() if all else Organization.objects.filter(pk=org)
        if not orgs.exists():
            raise CommandError(f"No organization found for id={org}.")

        output_path = Path(output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for organization in orgs:
                self._export_one(zf, organization, subfolder=all)

        self.stdout.write(self.style.SUCCESS(f"Wrote {output_path}"))

    # ------------------------------------------------------------------

    def _export_one(self, zf, org, *, subfolder):
        """Write every CSV for one business. Also called by accounts.privacy (no stdout needed)."""
        p = f"org_{org.pk}/" if subfolder else ""

        def table(name, headers, queryset, row):
            _write_csv(zf, f"{p}{name}.csv", headers, (row(obj) for obj in queryset.iterator(chunk_size=CHUNK)))

        # ---- Stock ----
        table("units", ["id", "name", "abbreviation", "allow_decimal"],
              Unit.objects.filter(organization=org),
              lambda u: [u.pk, u.name, u.abbreviation, u.allow_decimal])

        table("products",
              ["id", "name", "sku", "category", "product_type", "unit", "price", "cost_price", "stock_quantity",
               "low_stock_threshold", "barcode", "has_variants", "has_price_tiers", "track_expiry"],
              Product.objects.filter(organization=org).select_related("unit"),
              lambda x: [x.pk, x.name, x.sku, x.category, x.product_type, x.unit.abbreviation if x.unit else "",
                         x.price, x.cost_price, x.stock_quantity, x.low_stock_threshold, x.barcode,
                         x.has_variants, x.has_price_tiers, x.track_expiry])

        table("stock_movements",
              ["id", "product_id", "product", "quantity", "movement_type", "reason", "reference", "supplier_id",
               "unit_cost", "adjusted_by_id", "created_at"],
              StockMovement.objects.filter(organization=org).select_related("product"),
              lambda m: [m.pk, m.product_id, m.product.name, m.quantity, m.movement_type, m.reason, m.reference,
                         m.supplier_id, m.unit_cost, m.adjusted_by_id, m.created_at])

        table("recipes", ["id", "product_id", "notes", "created_at"],
              Recipe.objects.filter(organization=org),
              lambda r: [r.pk, r.product_id, r.notes, r.created_at])

        table("recipe_items", ["id", "recipe_id", "raw_material_id", "quantity"],
              RecipeItem.objects.filter(recipe__organization=org),
              lambda i: [i.pk, i.recipe_id, i.raw_material_id, i.quantity])

        table("production_records", ["id", "product_id", "quantity_produced", "produced_by_id", "produced_at", "notes"],
              ProductionRecord.objects.filter(organization=org),
              lambda r: [r.pk, r.product_id, r.quantity_produced, r.produced_by_id, r.produced_at, r.notes])

        # ---- Sales and customers ----
        table("sales",
              ["id", "customer_id", "customer", "payment_method", "total", "amount_paid", "due_date",
               "created_by_id", "created_at"],
              Sale.objects.filter(organization=org).select_related("customer"),
              lambda s: [s.pk, s.customer_id, s.customer.name if s.customer else "", s.payment_method, s.total,
                         s.amount_paid, s.due_date, s.created_by_id, s.created_at])

        table("sale_items", ["id", "sale_id", "product_id", "product", "quantity", "unit_price", "unit_cost"],
              SaleItem.objects.filter(sale__organization=org).select_related("product"),
              lambda i: [i.pk, i.sale_id, i.product_id, i.product.name, i.quantity, i.unit_price, i.unit_cost])

        table("customers",
              ["id", "name", "phone", "location", "opening_balance", "outstanding_balance", "is_active", "created_at"],
              Customer.objects.filter(organization=org),
              lambda c: [c.pk, c.name, c.phone, c.location, c.opening_balance, c.outstanding_balance,
                         c.is_active, c.created_at])

        table("customer_payments",
              ["id", "customer_id", "amount", "payment_method", "reference", "created_by_id", "created_at"],
              CustomerPayment.objects.filter(organization=org),
              lambda x: [x.pk, x.customer_id, x.amount, x.payment_method, x.reference, x.created_by_id, x.created_at])

        table("payment_allocations", ["id", "payment_id", "sale_id", "amount", "created_at"],
              PaymentAllocation.objects.filter(organization=org),
              lambda a: [a.pk, a.payment_id, a.sale_id, a.amount, a.created_at])

        # ---- Suppliers and expenses ----
        table("suppliers",
              ["id", "name", "phone", "email", "address", "opening_balance", "outstanding_balance", "is_active",
               "created_at"],
              Supplier.objects.filter(organization=org),
              lambda s: [s.pk, s.name, s.phone, s.email, s.address, s.opening_balance, s.outstanding_balance,
                         s.is_active, s.created_at])

        table("supplier_payments",
              ["id", "supplier_id", "date", "amount", "method", "reference", "notes", "created_by_id", "created_at"],
              SupplierPayment.objects.filter(organization=org),
              lambda x: [x.pk, x.supplier_id, x.date, x.amount, x.method, x.reference, x.notes,
                         x.created_by_id, x.created_at])

        table("expense_categories", ["id", "name"],
              ExpenseCategory.objects.filter(organization=org),
              lambda c: [c.pk, c.name])

        # all_objects: voided expenses are history and stay in the export.
        table("expenses",
              ["id", "date", "category_id", "category", "description", "amount", "supplier_id", "supplier",
               "on_credit", "payment_method", "is_void", "void_reason", "voided_at", "created_by_id", "created_at"],
              Expense.all_objects.filter(organization=org).select_related("category", "supplier"),
              lambda e: [e.pk, e.date, e.category_id, e.category.name if e.category else "", e.description,
                         e.amount, e.supplier_id, e.supplier.name if e.supplier else "", e.on_credit,
                         e.payment_method, e.is_void, e.void_reason, e.voided_at, e.created_by_id, e.created_at])

        # ---- Team records (no personal contact details or identity documents) ----
        table("team", ["membership_id", "username", "name", "role", "is_active", "joined_at"],
              Membership.objects.filter(organization=org).select_related("user", "user__profile", "role"),
              lambda m: [m.pk, m.user.username, _name(m.user), m.role.slug, m.is_active, m.joined_at])

        table("tasks", ["id", "membership_id", "title", "description", "due_date", "is_completed", "completed_at",
                        "created_at"],
              Task.objects.filter(membership__organization=org),
              lambda t: [t.pk, t.membership_id, t.title, t.description, t.due_date, t.is_completed,
                         t.completed_at, t.created_at])

        table("staff_expense_claims",
              ["id", "membership_id", "amount", "category", "description", "status", "reviewed_by_id", "reviewed_at",
               "created_at"],
              ExpenseRequest.objects.filter(membership__organization=org),
              lambda r: [r.pk, r.membership_id, r.amount, r.category, r.description, r.status, r.reviewed_by_id,
                         r.reviewed_at, r.created_at])

        table("staff_requests",
              ["id", "membership_id", "request_type", "description", "status", "reviewed_by_id", "reviewed_at",
               "created_at"],
              EmployeeRequest.objects.filter(membership__organization=org),
              lambda r: [r.pk, r.membership_id, r.request_type, r.description, r.status, r.reviewed_by_id,
                         r.reviewed_at, r.created_at])

        table("attendance", ["id", "membership_id", "date", "status", "check_in", "check_out", "notes"],
              AttendanceRecord.objects.filter(membership__organization=org),
              lambda a: [a.pk, a.membership_id, a.date, a.status, a.check_in, a.check_out, a.notes])

        # ---- Billing ----
        table("subscription_invoices", ["invoice_number", "amount", "period_start", "period_end", "status", "created_at"],
              Invoice.objects.filter(subscription__organization=org),
              lambda i: [i.invoice_number, i.amount, i.period_start, i.period_end, i.status, i.created_at])

        zf.writestr(f"{p}README.txt", (
            f"ChumaFlow export for {org.name}\n"
            f"Exported on {date.today().isoformat()}\n\n"
            "One CSV per kind of record, UTF-8 (opens in Excel).\n"
            "Expenses include voided ones (is_void = 1) so history stays complete.\n"
            "Text that starts with = + - or @ has a leading apostrophe, so a spreadsheet cannot run it as a formula.\n"
            "Team files list names and roles only; contact details belong to each person.\n"
        ))
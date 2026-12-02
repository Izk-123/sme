"""
`manage.py export_all` — dump every row of an organization's data to a
ZIP of CSVs.

PRD-07: "export of all data". The UI export (sales.views.ProductExportView)
covers products only; this command covers everything, on demand, for
backup or migration.

Usage:

    python manage.py export_all --org=1 --output=backup.zip
    python manage.py export_all --all --output=all.zip

`--all` exports every organization into one ZIP, with subfolders per
org id.
"""
import csv
import io
import zipfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from customers.models import Customer, Payment as CustomerPayment
from expenses.models import Expense
from organizations.models import Organization
from sales.models import (
    Product, ProductionRecord, Recipe, RecipeItem, Sale, SaleItem,
    StockMovement, Unit,
)
from suppliers.models import Supplier, SupplierPayment


def _write_csv(zf, path, headers, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    zf.writestr(path, buf.getvalue())


def _serialise(value):
    """Flatten a model value into a CSV-safe string."""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


class Command(BaseCommand):
    help = "Export all data for one or more organizations to a ZIP of CSVs."

    def add_arguments(self, parser):
        parser.add_argument("--org", type=int, help="Organization id to export.")
        parser.add_argument(
            "--all", action="store_true",
            help="Export every organization into subfolders.",
        )
        parser.add_argument(
            "--output", required=True,
            help="Path to the output ZIP file.",
        )

    def handle(self, *args, org=None, all=False, output, **options):
        if not org and not all:
            raise CommandError("Pass --org=<id> or --all.")

        orgs = (
            Organization.objects.all() if all
            else Organization.objects.filter(pk=org)
        )
        if not orgs.exists():
            raise CommandError(f"No organization found for id={org}.")

        output_path = Path(output).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for organization in orgs:
                self._export_one(zf, organization, subfolder=all)

        self.stdout.write(self.style.SUCCESS(
            f"Wrote {output_path}"
        ))

    # ------------------------------------------------------------------

    def _export_one(self, zf, org, *, subfolder):
        prefix = f"org_{org.pk}/" if subfolder else ""

        _write_csv(
            zf, f"{prefix}products.csv",
            ["id", "name", "sku", "category", "product_type", "unit",
             "price", "cost_price", "stock_quantity",
             "low_stock_threshold", "barcode"],
            [
                [
                    p.pk, p.name, p.sku, p.category, p.product_type,
                    p.unit.abbreviation if p.unit else "",
                    p.price, p.cost_price, p.stock_quantity,
                    p.low_stock_threshold, p.barcode,
                ]
                for p in Product.objects.filter(organization=org).select_related("unit")
            ],
        )

        _write_csv(
            zf, f"{prefix}units.csv",
            ["id", "name", "abbreviation", "allow_decimal"],
            [
                [u.pk, u.name, u.abbreviation, u.allow_decimal]
                for u in Unit.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}sales.csv",
            ["id", "customer_id", "payment_method", "total", "amount_paid",
             "due_date", "created_at"],
            [
                [s.pk, s.customer_id, s.payment_method, s.total,
                 s.amount_paid, _serialise(s.due_date), _serialise(s.created_at)]
                for s in Sale.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}sale_items.csv",
            ["id", "sale_id", "product_id", "quantity", "unit_price", "unit_cost"],
            [
                [i.pk, i.sale_id, i.product_id, i.quantity, i.unit_price, i.unit_cost]
                for i in SaleItem.objects.filter(sale__organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}customers.csv",
            ["id", "name", "phone", "outstanding_balance", "is_active"],
            [
                [c.pk, c.name, getattr(c, "phone", ""),
                 getattr(c, "outstanding_balance", ""),
                 getattr(c, "is_active", True)]
                for c in Customer.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}customer_payments.csv",
            ["id", "customer_id", "amount", "created_at"],
            [
                [p.pk, p.customer_id, p.amount, _serialise(p.created_at)]
                for p in CustomerPayment.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}suppliers.csv",
            ["id", "name", "phone", "outstanding_balance", "is_active"],
            [
                [s.pk, s.name, getattr(s, "phone", ""),
                 getattr(s, "outstanding_balance", ""),
                 getattr(s, "is_active", True)]
                for s in Supplier.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}supplier_payments.csv",
            ["id", "supplier_id", "amount", "date", "method"],
            [
                [p.pk, p.supplier_id, p.amount, _serialise(p.date),
                 getattr(p, "method", "")]
                for p in SupplierPayment.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}expenses.csv",
            ["id", "category_id", "amount", "date", "on_credit"],
            [
                [e.pk, getattr(e, "category_id", ""), e.amount,
                 _serialise(e.date), getattr(e, "on_credit", False)]
                for e in Expense.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}stock_movements.csv",
            ["id", "product_id", "quantity", "movement_type", "reason",
             "unit_cost", "supplier_id", "adjusted_by_id", "created_at"],
            [
                [m.pk, m.product_id, m.quantity, m.movement_type, m.reason,
                 m.unit_cost, m.supplier_id,
                 getattr(m, "adjusted_by_id", ""),
                 _serialise(m.created_at)]
                for m in StockMovement.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}recipes.csv",
            ["id", "product_id", "notes"],
            [
                [r.pk, r.product_id, r.notes]
                for r in Recipe.objects.filter(organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}recipe_items.csv",
            ["id", "recipe_id", "raw_material_id", "quantity"],
            [
                [ri.pk, ri.recipe_id, ri.raw_material_id, ri.quantity]
                for ri in RecipeItem.objects.filter(recipe__organization=org)
            ],
        )

        _write_csv(
            zf, f"{prefix}production_records.csv",
            ["id", "product_id", "quantity_produced", "produced_by_id",
             "produced_at", "notes"],
            [
                [pr.pk, pr.product_id, pr.quantity_produced,
                 getattr(pr, "produced_by_id", ""),
                 _serialise(pr.produced_at), pr.notes]
                for pr in ProductionRecord.objects.filter(organization=org)
            ],
        )
"""
Sales, products and stock movements.

Money rules this module encodes
-------------------------------
  * `SaleItem.unit_cost` — the cost of one unit AT THE MOMENT OF SALE.
    Reports use COALESCE(unit_cost, product.cost_price) so historical
    profit is frozen once the sale happens.

  * `StockMovement.unit_cost` — the cost of one unit on a DELIVERY.

  * `Sale.amount_paid` — cash/mobile money handed over at the time of
    sale. The unpaid part is `total - amount_paid`.

  * `Sale.due_date` — optional; ageing falls back to created_at + 30d.

  * `Sale.submission_token` — idempotency token, unique. `NULL` allowed
    for programmatic creation; Postgres permits many NULLs under a
    UNIQUE constraint.

SRS §6.3 coverage
-----------------
  PRD-01  Products: price, cost, stock, low-stock, SKU, barcode.
          SKU unique per org. Barcode ALSO unique per org (conditional
          index below — non-empty only). ✅
  PRD-02  Receive stock with supplier/cost/paid-now. ✅ (in views)
  PRD-03  Stock adjustments with reason + user. StockMovement carries
          both. ✅
  PRD-04  Units — `Unit` model + `Product.unit` FK. Decimal quantities
          are structurally supported (Unit.allow_decimal) but the
          migration of stock_quantity → DecimalField is deferred. See
          the note below. 🟡
  PRD-05  Product.product_type + Recipe / RecipeItem / ProductionRecord.
          Models are in place; forms/views for recipes and production
          are a follow-up sprint. 🟡
  PRD-06  has_variants / has_price_tiers / track_expiry flags. Fields
          only. 🟡
  PRD-07  Import/export — see sales/services.py and
          sales/management/commands/export_all.py. ✅
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from customers.models import Customer
from organizations.models import Organization


# =============================================================================
# Units of measure (PRD-04)
# =============================================================================

class Unit(models.Model):
    """
    A unit of measure. Organization-scoped so each business can use its
    own abbreviations without collisions (a shop selling in "bags" and
    a bakery selling in "dozens" never see each other's units).

    `allow_decimal` is a *hint* to the UI (and to future report code)
    that this unit can be fractional. The current Product.stock_quantity
    is still an IntegerField — see the note on Product. Migrating it to
    DecimalField is a dedicated sprint because every arithmetic site in
    views, reports, and forms must be updated together.
    """

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="units",
    )
    name = models.CharField(
        max_length=30, help_text="e.g. Piece, Kilogram, Litre.",
    )
    abbreviation = models.CharField(
        max_length=10, help_text="e.g. pc, kg, L. Used in reports and labels.",
    )
    allow_decimal = models.BooleanField(
        default=False,
        help_text=(
            "True for units that can be fractional (kg, litre). "
            "False for whole-item units (piece, box, bag)."
        ),
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "Unit"
        verbose_name_plural = "Units"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "abbreviation"],
                name="uniq_unit_abbr_per_org",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.abbreviation})"


# =============================================================================
# Products (PRD-01, PRD-04, PRD-05, PRD-06)
# =============================================================================

class Product(models.Model):
    """
    A product the business sells, uses, or manufactures.

    `stock_quantity` is an IntegerField for now. PRD-04 asks for decimal
    quantities; migrating this field to DecimalField is safe at the
    schema level but requires updating every view (`-qty` arithmetic),
    form (IntegerField → DecimalField), and template that displays the
    number. That work is deliberately deferred to a dedicated sprint
    so it doesn't ride along with a feature delivery.

    What this delivery *does* provide for PRD-04:
      * `unit` FK to Unit
      * `Unit.allow_decimal` hint

    When the migration lands, the flag tells the developer which
    products need UI changes (kg, litre) and which don't (piece).
    """

    PRODUCT_TYPES = [
        ("goods", "Goods"),
        ("service", "Service (no stock)"),
        ("raw_material", "Raw Material"),
        ("made_product", "Made Product"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="products",
    )
    sku = models.CharField(
        max_length=50, blank=True, null=True,
        help_text="Stock Keeping Unit. Unique within your business.",
    )
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=100, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2)

    cost_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="What this product costs us to buy.",
    )
    stock_quantity = models.IntegerField(default=0)
    barcode = models.CharField(
        max_length=100, blank=True, db_index=True,
        help_text="Internal barcode. Not a real EAN-13 — see sales.utils.generate_barcode.",
    )
    low_stock_threshold = models.PositiveIntegerField(
        default=5, help_text="Alert when stock falls below this number.",
    )

    # PRD-04: unit of measure. Nullable for pre-unit products so the
    # migration is additive.
    unit = models.ForeignKey(
        Unit, on_delete=models.PROTECT, null=True, blank=True,
        related_name="products",
        help_text="Unit of measure (piece, kg, …). See PRD-04.",
    )

    # PRD-05: product kind. Services skip stock entirely; raw materials
    # and made products use recipes (Recipe model below).
    product_type = models.CharField(
        max_length=20, choices=PRODUCT_TYPES, default="goods",
        help_text="Services have no stock. Raw materials and made products use recipes.",
    )

    # PRD-06: feature flags. The full UI for variants, price tiers, and
    # batches is a later phase; the flags reserve the schema shape now.
    has_variants = models.BooleanField(default=False)
    has_price_tiers = models.BooleanField(default=False)
    track_expiry = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]
        verbose_name = "Product"
        verbose_name_plural = "Products"
        constraints = [
            # PRD-01: SKU unique per business.
            models.UniqueConstraint(
                fields=["organization", "sku"],
                name="uniq_sku_per_org",
            ),
            # PRD-01: barcode ALSO unique per business, but only when
            # non-empty. Products without a barcode all share ""; without
            # the condition the constraint would reject every product
            # after the first.
            models.UniqueConstraint(
                fields=["organization", "barcode"],
                condition=Q(barcode__gt=""),
                name="uniq_barcode_per_org",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "product_type"],
                name="prod_org_type_idx",
            ),
        ]

    def __str__(self):
        return self.name

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------

    @property
    def is_low_stock(self):
        if self.product_type == "service":
            return False
        return self.stock_quantity <= self.low_stock_threshold

    @property
    def retail_value(self):
        return self.price * self.stock_quantity

    @property
    def cost_value(self):
        """Cost-basis value of on-hand stock. None when cost is unknown."""
        if self.cost_price is None:
            return None
        return self.cost_price * self.stock_quantity

    @property
    def is_stock_tracked(self):
        """Services have no stock and are never touched by adjustments."""
        return self.product_type != "service"

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------

    def save(self, *args, **kwargs):
        if not self.sku:
            self.sku = uuid.uuid4().hex[:8].upper()
        if not self.barcode:
            from .utils import generate_barcode
            self.barcode = generate_barcode()
        super().save(*args, **kwargs)


# =============================================================================
# Stock movements (PRD-02, PRD-03)
# =============================================================================

class StockMovement(models.Model):
    """
    One line of stock in (positive quantity) or stock out (negative).

    Adjustment movements use `reason` to say why; every movement stores
    `adjusted_by` so the audit trail is complete. Purchase movements
    use `supplier` and `unit_cost`.
    """

    MOVEMENT_TYPES = [
        ("purchase", "Purchase"),
        ("sale", "Sale"),
        ("adjustment", "Adjustment"),
    ]

    # PRD-03: required for adjustment movements, blank otherwise.
    ADJUSTMENT_REASONS = [
        ("damaged", "Damaged"),
        ("expired", "Expired"),
        ("count_correction", "Count Correction"),
        ("theft", "Theft"),
        ("wastage", "Wastage"),
        ("other", "Other"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="stock_movements",
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="stock_movements",
    )
    quantity = models.IntegerField(
        help_text="Positive for stock in, negative for stock out.",
    )
    movement_type = models.CharField(max_length=20, choices=MOVEMENT_TYPES)
    reference = models.CharField(max_length=100, blank=True)
    supplier = models.ForeignKey(
        "suppliers.Supplier", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="stock_movements",
    )
    unit_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="What was paid per unit on this delivery.",
    )

    # PRD-03: reason for an adjustment, and who made it.
    reason = models.CharField(
        max_length=30, choices=ADJUSTMENT_REASONS, blank=True,
        help_text="Required for adjustment movements.",
    )
    adjusted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="stock_adjustments",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Stock Movement"
        verbose_name_plural = "Stock Movements"
        indexes = [
            models.Index(
                fields=["organization", "movement_type", "-created_at"],
                name="sm_org_type_created_idx",
            ),
        ]

    def __str__(self):
        return f"{self.product.name} {self.quantity:+d} ({self.movement_type})"

    @property
    def line_total(self):
        """Delivery total for a purchase, or None when cost is unknown."""
        cost = self.unit_cost
        if cost is None:
            cost = getattr(self.product, "cost_price", None)
        if cost is None:
            return None
        return self.quantity * cost


# =============================================================================
# Recipes and production (PRD-05)
# =============================================================================
#
# A made_product has a Recipe listing raw_materials (also Product rows
# with product_type="raw_material"). Each RecipeItem says how much raw
# material one unit of the made product consumes.
#
# ProductionRecord logs a batch. Creating a ProductionRecord should:
#   * decrement each raw material by quantity_produced * recipe_item.quantity
#   * increment the made product by quantity_produced
# The stock arithmetic is deliberately NOT in this model's save() — it
# belongs in a service that locks rows and writes StockMovements in one
# transaction. That service is a follow-up sprint. The models are here
# so the schema shape is stable now.

class Recipe(models.Model):
    """Recipe for a made product. One recipe per made product."""

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="recipes",
    )
    product = models.OneToOneField(
        Product, on_delete=models.CASCADE, related_name="recipe",
        help_text="The made product this recipe produces.",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Recipe for {self.product.name}"


class RecipeItem(models.Model):
    recipe = models.ForeignKey(
        Recipe, on_delete=models.CASCADE, related_name="items",
    )
    raw_material = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="used_in_recipes",
    )
    quantity = models.IntegerField(
        default=1,
        help_text="How much of the raw material per unit of the made product.",
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipe", "raw_material"],
                name="uniq_recipe_item",
            ),
        ]

    def __str__(self):
        return f"{self.quantity} x {self.raw_material.name}"


class ProductionRecord(models.Model):
    """A batch of a made product that was produced."""

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE,
        related_name="production_records",
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT,
        related_name="production_records",
    )
    quantity_produced = models.IntegerField(default=1)
    produced_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True,
    )
    produced_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-produced_at"]

    def __str__(self):
        return f"{self.quantity_produced} x {self.product.name}"


# =============================================================================
# Sales (unchanged from prior delivery)
# =============================================================================

class Sale(models.Model):
    PAYMENT_METHODS = [
        ("cash", "Cash"),
        ("airtel_money", "Airtel Money"),
        ("tnm_mpamba", "TNM Mpamba"),
        ("bank", "Bank Transfer"),
        ("credit", "Credit"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="sales",
    )
    customer = models.ForeignKey(
        Customer, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="sales",
    )
    payment_method = models.CharField(
        max_length=20, choices=PAYMENT_METHODS, default="cash",
    )
    amount_paid = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Cash or mobile money received at the time of sale.",
    )
    due_date = models.DateField(
        null=True, blank=True,
        help_text="When the unpaid portion is due. Optional.",
    )
    submission_token = models.CharField(
        max_length=64, blank=True, null=True, unique=True,
        help_text="Internal idempotency token for the sale form.",
    )
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="sales_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["organization", "-created_at"],
                name="sale_org_created_idx",
            ),
        ]

    def __str__(self):
        return f"Sale #{self.pk} - {self.total}"

    def recalculate_total(self):
        self.total = sum((item.subtotal() for item in self.items.all()), 0)
        self.save(update_fields=["total"])

    @property
    def outstanding(self):
        return max(self.total - (self.amount_paid or 0), 0)

    @property
    def is_fully_paid(self):
        return (self.amount_paid or 0) >= self.total

    @property
    def is_credit(self):
        return not self.is_fully_paid

    @property
    def status(self):
        if self.is_fully_paid:
            return "paid"
        if (self.amount_paid or 0) > 0:
            return "partial"
        return "unpaid"


class SaleItem(models.Model):
    sale = models.ForeignKey(
        Sale, on_delete=models.CASCADE, related_name="items",
    )
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    unit_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text=(
            "Product cost at the time of sale. Historical profit uses "
            "this, not the current cost."
        ),
    )

    class Meta:
        ordering = ["pk"]

    def subtotal(self):
        return self.quantity * self.unit_price

    def line_cost(self):
        cost = self.unit_cost
        if cost is None:
            cost = getattr(self.product, "cost_price", None)
        if cost is None:
            return None
        return self.quantity * cost

    def __str__(self):
        return f"{self.quantity} x {self.product.name}"
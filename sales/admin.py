from django.contrib import admin
from django.utils.html import format_html

from unfold.admin import ModelAdmin, TabularInline

from .models import (
    ProductionRecord, Product, Recipe, RecipeItem, Sale, SaleItem,
    StockMovement, Unit,
)


# =============================================================================
# Inlines
# =============================================================================

class SaleItemInline(TabularInline):
    model = SaleItem
    extra = 1
    readonly_fields = ("line_cost_display",)

    @admin.display(description="Line cost")
    def line_cost_display(self, obj):
        cost = obj.line_cost()
        return "—" if cost is None else f"{cost:,.2f}"


class RecipeItemInline(TabularInline):
    model = RecipeItem
    extra = 1
    autocomplete_fields = ("raw_material",)


# =============================================================================
# Units
# =============================================================================

@admin.register(Unit)
class UnitAdmin(ModelAdmin):
    list_display = ("name", "abbreviation", "organization", "allow_decimal")
    list_filter = ("organization", "allow_decimal")
    search_fields = ("name", "abbreviation")


# =============================================================================
# Products
# =============================================================================

@admin.register(Product)
class ProductAdmin(ModelAdmin):
    list_display = (
        "name", "organization", "product_type", "unit",
        "price", "cost_price", "stock_quantity", "low_stock_threshold",
        "stock_status",
    )
    list_filter = ("organization", "product_type", "unit", "category")
    search_fields = ("name", "sku", "barcode")
    fields = (
        "name", "organization", "sku", "category", "product_type",
        "unit", "price", "cost_price",
        "stock_quantity", "low_stock_threshold", "barcode",
        "has_variants", "has_price_tiers", "track_expiry",
    )

    @admin.display(description="Stock Status")
    def stock_status(self, obj):
        if obj.product_type == "service":
            return "—"
        if obj.is_low_stock:
            return format_html(
                '<span style="color:red;font-weight:bold;">Low Stock</span>',
            )
        return "OK"


# =============================================================================
# Recipes
# =============================================================================

@admin.register(Recipe)
class RecipeAdmin(ModelAdmin):
    list_display = ("product", "organization", "created_at")
    list_filter = ("organization",)
    search_fields = ("product__name",)
    autocomplete_fields = ("product",)
    inlines = [RecipeItemInline]


@admin.register(RecipeItem)
class RecipeItemAdmin(ModelAdmin):
    list_display = ("recipe", "raw_material", "quantity")
    search_fields = ("recipe__product__name", "raw_material__name")
    autocomplete_fields = ("recipe", "raw_material")


@admin.register(ProductionRecord)
class ProductionRecordAdmin(ModelAdmin):
    list_display = (
        "product", "quantity_produced", "produced_by", "produced_at",
    )
    list_filter = ("organization", "product")
    search_fields = ("product__name",)
    autocomplete_fields = ("product", "produced_by")
    date_hierarchy = "produced_at"


# =============================================================================
# Sales
# =============================================================================

@admin.register(Sale)
class SaleAdmin(ModelAdmin):
    list_display = (
        "id", "organization", "customer", "payment_method",
        "total", "amount_paid", "outstanding_display", "status_display",
        "due_date", "created_by", "created_at",
    )
    list_filter = (
        "payment_method", "organization", "due_date", "created_at",
    )
    search_fields = ("id", "customer__name", "created_by__username")
    inlines = [SaleItemInline]
    readonly_fields = ("submission_token", "created_at")
    date_hierarchy = "created_at"
    list_per_page = 50

    @admin.display(description="Status")
    def status_display(self, obj):
        labels = {
            "paid":    ("Paid",    "green"),
            "partial": ("Partial", "orange"),
            "unpaid":  ("Unpaid",  "red"),
        }
        label, colour = labels.get(obj.status, (obj.status, "gray"))
        return format_html(
            '<span style="color:{};font-weight:bold;">{}</span>',
            colour, label,
        )

    @admin.display(description="Outstanding")
    def outstanding_display(self, obj):
        if obj.outstanding <= 0:
            return "—"
        return format_html(
            '<span style="color:#b02a37;font-weight:bold;">{}</span>',
            f"{obj.outstanding:,.2f}",
        )


@admin.register(SaleItem)
class SaleItemAdmin(ModelAdmin):
    list_display = (
        "sale", "product", "quantity", "unit_price", "unit_cost",
        "line_cost_display",
    )
    list_filter = ("product__organization",)
    search_fields = ("sale__id", "product__name")
    autocomplete_fields = ("sale", "product")
    readonly_fields = ("unit_cost",)

    @admin.display(description="Line cost")
    def line_cost_display(self, obj):
        cost = obj.line_cost()
        return "—" if cost is None else f"{cost:,.2f}"


# =============================================================================
# Stock movements (purchase / sale / adjustment)
# =============================================================================

@admin.register(StockMovement)
class StockMovementAdmin(ModelAdmin):
    list_display = (
        "product", "quantity", "movement_type", "reason",
        "unit_cost", "supplier", "adjusted_by",
        "reference", "created_at",
    )
    list_filter = (
        "movement_type", "reason", "organization",
        "product", "supplier",
    )
    search_fields = ("product__name", "reference")
    readonly_fields = ("created_at",)
    date_hierarchy = "created_at"
    list_per_page = 100
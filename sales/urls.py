# sales/urls.py
"""
URL routing for the Sales app.
All endpoints are scoped to the current organization via middleware.
No app_name namespace: templates reference these paths with
{% url "record_sale" %} etc., and changing to a namespace would break
every link at once.
"""
from django.urls import path

from . import views

urlpatterns = [
    # ---------- Sales list ----------
    path("", views.SaleListView.as_view(), name="sale_list"),

    # ---------- Product CRUD ----------
    path("product/add/", views.ProductCreateView.as_view(), name="product_add"),
    path("product/<int:pk>/edit/", views.ProductUpdateView.as_view(), name="product_edit"),

    # ---------- Inventory management ----------
    path("inventory/", views.InventoryListView.as_view(), name="inventory_list"),
    path("receive/", views.ReceiveStockView.as_view(), name="receive_stock"),
    path("valuation/", views.StockValuationView.as_view(), name="stock_valuation"),

    # ---------- Record sale ----------
    path("record/", views.RecordSaleView.as_view(), name="record_sale"),
    path("record/submit/", views.CreateSaleView.as_view(), name="create_sale"),

    # ---------- HTMX helpers ----------
    path("record/add-row/", views.AddItemRowView.as_view(), name="add_item_row"),
    path("record/remove-row/", views.RemoveItemRowView.as_view(), name="remove_item_row"),
    path("record/calculate/", views.CalculateTotalsView.as_view(), name="calculate_totals"),

    # ---------- Barcode scanning ----------
    path("scan/", views.BarcodeScanView.as_view(), name="barcode_scan"),
    path("scan-product/", views.BarcodeScanProductView.as_view(), name="barcode_scan_product"),

    # ---------- Product label printing ----------
    path("product/<int:pk>/label/", views.ProductLabelView.as_view(), name="product_label"),
    
    # ---------- Stock adjustments ----------
    path("adjustments/", views.StockAdjustmentListView.as_view(), name="stock_adjustment_list"),
    path("adjustments/new/", views.StockAdjustmentView.as_view(), name="stock_adjustment_create"),

    # ---------- Product import / export ----------
    path("products/import/", views.ProductImportView.as_view(), name="product_import"),
    path("products/export/", views.ProductExportView.as_view(), name="product_export"),
]
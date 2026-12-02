"""
URL routes for the customers app (mounted at /customers/).

Literal segments at the same depth ("add/", "payment/add/") must come
BEFORE <int:pk>/ because Django does not backtrack once a converter fails.
No app_name: existing templates use {% url 'customer_list' %} directly.
"""
from django.urls import path

from . import views

urlpatterns = [
    path("", views.CustomerListView.as_view(), name="customer_list"),
    path("add/", views.CustomerCreateView.as_view(), name="customer_add"),
    path("payment/add/", views.PaymentCreateView.as_view(), name="payment_add"),

    path("<int:pk>/", views.CustomerDetailView.as_view(), name="customer_detail"),
    path("<int:pk>/edit/", views.CustomerUpdateView.as_view(), name="customer_edit"),
    path(
        "<int:pk>/toggle-active/",
        views.CustomerToggleActiveView.as_view(),
        name="customer_toggle_active",
    ),
]
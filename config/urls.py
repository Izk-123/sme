# config/urls.py
"""
Root URL configuration for ChumaFlow.

Path-priority rules:

  1. Admin first, so /admin/ never falls through to a catch-all.
  2. Allauth's own /login/ and /signup/ paths are *redirected* to
     ours BEFORE the allauth include. Without this, /accounts/login/
     and /accounts/signup/ are served by allauth's stock forms, which
     bypass our SignupForm (no phone, no business type) and our
     BusinessLoginView (no case-insensitive lookup, no message
     split).
  3. Allauth is included for the Google OAuth handshake only. Its
     own signup view is closed at the adapter layer
     (accounts.adapters.ChumaFlowAccountAdapter). The Google signup
     path is opened at the social adapter layer
     (accounts.adapters.ChumaFlowSocialAdapter).

Media files are served by Django only in development; in production
they are served by nginx.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    # ===== Django Admin =====
    path("admin/", admin.site.urls),

    # ===== Redirect allauth's stock auth pages to ours =====
    # These MUST come before the allauth include. query_string=True
    # preserves ?next=... across the redirect so login returns the
    # user where they started.
    path(
        "accounts/login/",
        RedirectView.as_view(pattern_name="login", query_string=True),
        name="allauth_login_redirect",
    ),
    path(
        "accounts/signup/",
        RedirectView.as_view(pattern_name="signup"),
        name="allauth_signup_redirect",
    ),

    # ===== django-allauth (OAuth only) =====
    # Provides /accounts/google/login/, /accounts/google/login/callback/,
    # /accounts/3rdparty/, and the internal /accounts/social/* helpers.
    # Its own login/signup are shadowed above.
    path("accounts/", include("allauth.urls")),

    # ===== Custom apps =====
    path("", include("accounts.urls")),   # auth, profile, team, invite, verify
    path("", include("core.urls")),       # dashboard, onboarding, landing

    path("sales/", include("sales.urls")),
    path("expenses/", include("expenses.urls")),
    path("reports/", include("reports.urls")),
    path("suppliers/", include("suppliers.urls")),
    path("customers/", include("customers.urls")),
    path("subscriptions/", include("subscriptions.urls")),
    path("payments/", include("payments.urls")),
]

# ===== Media (development only) =====
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
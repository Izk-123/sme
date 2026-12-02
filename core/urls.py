from django.urls import path

from . import views

urlpatterns = [
    # ---- Public landing ----
    path("", views.LandingPageView.as_view(), name="landing"),

    # ---- Dashboard ----
    path("dashboard/", views.DashboardView.as_view(), name="home"),
    path("dashboard/kpis/", views.DashboardKPIPartialView.as_view(), name="dashboard_kpis"),

    # ---- Action menus ----
    path("action-menu/", views.ActionMenuView.as_view(), name="action_menu"),
    path("more/", views.MoreMenuView.as_view(), name="more_menu"),

    # ---- First-login guidance (POST only): tour-seen | dismiss | restart ----
    path("get-started/<str:action>/", views.GetStartedActionView.as_view(), name="get_started_action"),

    # ---- Onboarding wizard ----
    path("onboarding/", views.OnboardingWizardView.as_view(), name="onboarding"),
    path("onboarding/step/<int:step>/", views.OnboardingStepView.as_view(), name="onboarding_step"),

    # ---- Activity log (ADM-03) and notification settings (ENG-09) ----
    path("activity/", views.AuditLogListView.as_view(), name="audit_log"),
    path("notifications/settings/", views.NotificationSettingsView.as_view(), name="notification_settings"),
]
from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

# LogoutView only accepts POST in Django 5+: templates need a small POST form for "Sign out".

urlpatterns = [
    # ---- Sign up, sign in, passwords ----
    path("signup/", views.SignupView.as_view(), name="signup"),
    path("login/", views.BusinessLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("change-password/", views.ChangePasswordView.as_view(), name="change_password"),
    path("password-reset/", views.PasswordResetRequestView.as_view(), name="password_reset"),
    path("password-reset/<str:uidb64>/<str:token>/", views.PasswordResetConfirmView.as_view(), name="password_reset_confirm"),

    # ---- Post-login routing (ours and Google's) ----
    path("post-login/", views.PostLoginRouterView.as_view(), name="post_login_router"),
    path("complete-signup/", views.CompleteSignupView.as_view(), name="complete_signup"),

    # ---- "My account" ----
    path("profile/", views.ProfileRedirectView.as_view(), name="profile"),
    path("settings/", views.SettingsView.as_view(), name="settings"),

    # ---- Team (permission: team.manage) ----
    path("team/", views.TeamListView.as_view(), name="team_list"),
    path("team/invite/", views.InviteEmployeeView.as_view(), name="invite_employee"),
    path("team/invite/success/", views.InviteSuccessView.as_view(), name="invite_success"),
    path("team/invitations/<int:pk>/revoke/", views.RevokeInvitationView.as_view(), name="revoke_invitation"),
    path("team/reset-access/done/", views.ResetAccessDoneView.as_view(), name="reset_access_done"),
    path("team/<int:pk>/edit/", views.TeamMemberEditView.as_view(), name="team_member_edit"),
    path("team/<int:pk>/toggle-active/", views.ToggleEmployeeActiveView.as_view(), name="toggle_employee_active"),
    path("team/<int:pk>/reset-access/", views.ResetAccessView.as_view(), name="reset_access"),

    # ---- Invitation acceptance (public) ----
    path("invite/<str:token>/", views.AcceptInvitationView.as_view(), name="accept_invitation"),

    # ---- Verification. The two literal paths MUST come before the <str:token> one. ----
    path("verify-email/required/", views.VerifyEmailRequiredView.as_view(), name="verify_email_required"),
    path("verify-email/resend/", views.ResendVerificationEmailView.as_view(), name="resend_verification_email"),
    path("verify-email/<str:token>/", views.VerifyEmailView.as_view(), name="verify_email"),
]
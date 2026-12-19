from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views, views_security as security, views_selfservice as selfservice

# LogoutView only accepts POST in Django 5+: templates need a small POST form for "Sign out".

urlpatterns = [
    # ---- Sign up, sign in, passwords ----
    path("signup/", views.SignupView.as_view(), name="signup"),
    path("login/", views.BusinessLoginView.as_view(), name="login"),
    path("login/code/", security.OtpRequestView.as_view(), name="otp_request"),
    path("login/code/verify/", security.OtpVerifyView.as_view(), name="otp_verify"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("change-password/", views.ChangePasswordView.as_view(), name="change_password"),
    path("password-reset/", views.PasswordResetRequestView.as_view(), name="password_reset"),
    path("password-reset/<str:uidb64>/<str:token>/", views.PasswordResetConfirmView.as_view(), name="password_reset_confirm"),

    # ---- Post-login routing (ours and Google's) ----
    path("post-login/", views.PostLoginRouterView.as_view(), name="post_login_router"),
    path("complete-signup/", views.CompleteSignupView.as_view(), name="complete_signup"),

    # ---- "My account", devices, privacy ----
    path("profile/", views.ProfileRedirectView.as_view(), name="profile"),
    path("settings/", views.SettingsView.as_view(), name="settings"),
    path("settings/devices/", security.DeviceListView.as_view(), name="devices"),
    path("settings/devices/sign-out-others/", security.SignOutOtherDevicesView.as_view(), name="devices_sign_out_others"),
    path("settings/devices/<int:pk>/sign-out/", security.SignOutDeviceView.as_view(), name="device_sign_out"),
    path("settings/privacy/", security.PrivacyView.as_view(), name="privacy"),
    path("settings/privacy/export/", security.PersonalExportView.as_view(), name="export_my_data"),
    path("settings/privacy/export-business/", security.BusinessExportView.as_view(), name="export_business_data"),
    path("settings/privacy/delete/", security.RequestDeletionView.as_view(), name="request_deletion"),
    path("settings/privacy/delete/cancel/", security.CancelDeletionView.as_view(), name="cancel_deletion"),

    # ---- Team (permission: team.manage). Literal paths come before team/<int:pk>/... ----
    path("team/", views.TeamListView.as_view(), name="team_list"),
    path("team/invite/", views.InviteEmployeeView.as_view(), name="invite_employee"),
    path("team/invite/success/", views.InviteSuccessView.as_view(), name="invite_success"),
    path("team/invitations/<int:pk>/revoke/", views.RevokeInvitationView.as_view(), name="revoke_invitation"),
    path("team/reset-access/done/", views.ResetAccessDoneView.as_view(), name="reset_access_done"),
    path("team/requests/", selfservice.TeamRequestsView.as_view(), name="team_requests"),
    path("team/requests/<str:kind>/<int:pk>/review/", selfservice.ReviewRequestView.as_view(), name="review_request"),
    path("team/tasks/new/", selfservice.TaskAssignView.as_view(), name="task_assign"),
    path("team/attendance/", selfservice.AttendanceDayView.as_view(), name="team_attendance"),
    path("team/<int:pk>/edit/", views.TeamMemberEditView.as_view(), name="team_member_edit"),
    path("team/<int:pk>/toggle-active/", views.ToggleEmployeeActiveView.as_view(), name="toggle_employee_active"),
    path("team/<int:pk>/reset-access/", views.ResetAccessView.as_view(), name="reset_access"),

    # ---- Staff self-service (ACCT-70 to 73) ----
    path("me/", selfservice.SelfServicePortalView.as_view(), name="self_service"),
    path("me/tasks/<int:pk>/toggle/", selfservice.TaskToggleView.as_view(), name="task_toggle"),
    path("me/expense-requests/new/", selfservice.ExpenseRequestCreateView.as_view(), name="expense_request_new"),
    path("me/requests/new/", selfservice.EmployeeRequestCreateView.as_view(), name="employee_request_new"),
    path("me/requests/", selfservice.MyRequestsView.as_view(), name="my_requests"),
    path("me/attendance/", selfservice.MyAttendanceView.as_view(), name="my_attendance"),
    path("me/receipts/<int:pk>/", selfservice.ReceiptView.as_view(), name="receipt_download"),

    # ---- Staff two-factor (ACCT-82) ----
    path("staff/2fa/", security.StaffTwoFactorVerifyView.as_view(), name="staff_2fa"),
    path("staff/2fa/setup/", security.StaffTwoFactorSetupView.as_view(), name="staff_2fa_setup"),
    path("staff/2fa/backup-codes/", security.StaffTwoFactorBackupView.as_view(), name="staff_2fa_backup"),

    # ---- Invitation acceptance (public) ----
    path("invite/<str:token>/", views.AcceptInvitationView.as_view(), name="accept_invitation"),

    # ---- Verification. The two literal paths MUST come before the <str:token> one. ----
    path("verify-email/required/", views.VerifyEmailRequiredView.as_view(), name="verify_email_required"),
    path("verify-email/resend/", views.ResendVerificationEmailView.as_view(), name="resend_verification_email"),
    path("verify-email/<str:token>/", views.VerifyEmailView.as_view(), name="verify_email"),
]
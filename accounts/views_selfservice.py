"""
Staff self-service (SRS ACCT-70 to 73).
  Employee ("My work"): own tasks (mark done), submit expense claims and requests, see their
                        status, view their own attendance.
  Owner:                review claims and requests (approve / reject), assign tasks, record
                        daily attendance.

Rules: every query is scoped to the person's own active membership (employee pages) or to the
organization (owner pages); nobody reviews their own request; APPROVING A CLAIM DOES NOT CREATE AN
EXPENSE (ACCT-73): the owner records it under Expenses. These pages are not blocked in read-only
mode: they are people records, not business records.
"""
import calendar
from datetime import date, datetime

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import CreateView, FormView, TemplateView

from core.audit import record
from core.models import AuditAction
from core.notifications import notify_user
from core.permissions import OrganizationMixin, Perm, PermissionRequiredMixin, roles_with

from .forms_selfservice import EmployeeRequestForm, ExpenseRequestForm, TaskAssignForm
from .models import AttendanceRecord, EmployeeRequest, ExpenseRequest, Membership, Task


class SelfServiceMixin(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin):
    required_permission = Perm.SELF_SERVICE_USE


class ReviewMixin(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin):
    required_permission = Perm.SELF_SERVICE_REVIEW


def _notify_reviewers(organization, title, message, exclude_user):
    """Tell everyone who can review (owners) that something is waiting."""
    reviewers = (
        Membership.objects.filter(organization=organization, is_active=True, role__slug__in=roles_with(Perm.SELF_SERVICE_REVIEW))
        .exclude(user=exclude_user).select_related("user")
    )
    for membership in reviewers:
        notify_user(membership.user, title, message, level="info", url=reverse("team_requests"))


# =============================================================================
# Employee side
# =============================================================================

class SelfServicePortalView(SelfServiceMixin, TemplateView):
    template_name = "accounts/self_service/portal.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        membership, today = self.request.membership, timezone.localdate()
        month = AttendanceRecord.objects.filter(membership=membership, date__year=today.year, date__month=today.month)
        context.update({
            "open_tasks": membership.tasks.filter(is_completed=False),
            "done_tasks": membership.tasks.filter(is_completed=True)[:5],
            "expense_requests": membership.expense_requests.all()[:5],
            "employee_requests": membership.requests.all()[:5],
            "attendance_summary": {r["status"]: r["n"] for r in month.values("status").annotate(n=Count("id"))},
        })
        return context


class TaskToggleView(SelfServiceMixin, View):
    """POST: mark one of YOUR tasks done (or reopen it with done=0)."""

    def post(self, request, pk):
        task = get_object_or_404(Task, pk=pk, membership=request.membership)
        done = request.POST.get("done", "1") != "0"
        task.is_completed = done
        task.completed_at = timezone.now() if done else None
        task.save(update_fields=["is_completed", "completed_at"])

        target = request.POST.get("next", "")
        if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
            return redirect(target)
        return redirect("self_service")


class ExpenseRequestCreateView(SelfServiceMixin, CreateView):
    template_name = "accounts/self_service/expense_request_form.html"
    form_class = ExpenseRequestForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["category_names"] = list(self.request.organization.expense_categories.values_list("name", flat=True))
        return context

    @transaction.atomic
    def form_valid(self, form):
        form.instance.membership = self.request.membership
        response = super().form_valid(form)
        _notify_reviewers(
            self.request.organization, "New expense claim",
            f"{self.request.user.username} claimed {form.instance.amount:,.2f} for {form.instance.category}.",
            exclude_user=self.request.user,
        )
        messages.success(self.request, "Claim sent. You'll be notified when it is reviewed.")
        return response

    def get_success_url(self):
        return reverse("my_requests")


class EmployeeRequestCreateView(SelfServiceMixin, CreateView):
    template_name = "accounts/self_service/employee_request_form.html"
    form_class = EmployeeRequestForm

    @transaction.atomic
    def form_valid(self, form):
        form.instance.membership = self.request.membership
        response = super().form_valid(form)
        _notify_reviewers(
            self.request.organization, "New staff request",
            f"{self.request.user.username}: {form.instance.get_request_type_display()} request.",
            exclude_user=self.request.user,
        )
        messages.success(self.request, "Request sent. You'll be notified when it is reviewed.")
        return response

    def get_success_url(self):
        return reverse("my_requests")


class MyRequestsView(SelfServiceMixin, TemplateView):
    template_name = "accounts/self_service/my_requests.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["expense_requests"] = self.request.membership.expense_requests.all()[:50]
        context["employee_requests"] = self.request.membership.requests.all()[:50]
        return context


class MyAttendanceView(SelfServiceMixin, TemplateView):
    """Your own attendance, one month at a time (?month=YYYY-MM). View-only."""

    template_name = "accounts/self_service/my_attendance.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        try:
            year, month = map(int, (self.request.GET.get("month") or "").split("-"))
            first = date(year, month, 1)
        except ValueError:
            first = timezone.localdate().replace(day=1)
        records = AttendanceRecord.objects.filter(
            membership=self.request.membership, date__year=first.year, date__month=first.month,
        ).order_by("date")
        context.update({
            "records": records, "month": first, "days_in_month": calendar.monthrange(first.year, first.month)[1],
            "summary": {r["status"]: r["n"] for r in records.values("status").annotate(n=Count("id"))},
        })
        return context


class ReceiptView(LoginRequiredMixin, OrganizationMixin, View):
    """
    Receipts are private: only the claimant and reviewers in the SAME business can open one. Also
    block /media/expense_receipts/ in nginx so the file isn't reachable directly.
    """

    def get(self, request, pk):
        claim = get_object_or_404(
            ExpenseRequest.objects.select_related("membership"), pk=pk, membership__organization=request.organization,
        )
        is_claimant = claim.membership.user_id == request.user.pk
        can_review = request.membership and request.membership.role.slug in roles_with(Perm.SELF_SERVICE_REVIEW)
        if not (is_claimant or can_review) or not claim.receipt:
            raise Http404
        return FileResponse(claim.receipt.open("rb"))


# =============================================================================
# Owner side
# =============================================================================

class TeamRequestsView(ReviewMixin, TemplateView):
    template_name = "accounts/self_service/team_requests.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        org = self.request.organization
        claims = ExpenseRequest.objects.filter(membership__organization=org).select_related("membership__user")
        requests_ = EmployeeRequest.objects.filter(membership__organization=org).select_related("membership__user")
        context.update({
            "pending_claims": claims.filter(status="pending"), "recent_claims": claims.exclude(status="pending")[:20],
            "pending_requests": requests_.filter(status="pending"), "recent_requests": requests_.exclude(status="pending")[:20],
        })
        return context


class ReviewRequestView(ReviewMixin, View):
    """POST decision=approved|rejected for an expense claim (kind=expense) or a request (kind=request)."""

    MODELS = {"expense": ExpenseRequest, "request": EmployeeRequest}

    def post(self, request, kind, pk):
        model = self.MODELS.get(kind)
        decision = request.POST.get("decision")
        if model is None:
            raise Http404
        if decision not in ("approved", "rejected"):
            return HttpResponseBadRequest("Choose approve or reject.")

        with transaction.atomic():
            item = get_object_or_404(
                model.objects.select_for_update(of=("self",)).select_related("membership__user"),
                pk=pk, membership__organization=request.organization,
            )
            if item.status != "pending":
                messages.info(request, "That was already reviewed.")
                return redirect("team_requests")
            if item.membership.user_id == request.user.pk:
                messages.error(request, "You can't review your own request. Ask another owner.")
                return redirect("team_requests")

            item.status, item.reviewed_by, item.reviewed_at = decision, request.user, timezone.now()
            item.save(update_fields=["status", "reviewed_by", "reviewed_at"])
            record(AuditAction.REQUEST_REVIEWED, request=request, target=item, organization=request.organization,
                   summary=f"{decision.title()}: {item} (by {request.user.username})")

        notify_user(
            item.membership.user, f"Your {'claim' if kind == 'expense' else 'request'} was {decision}",
            "Open My work to see the details.", level="success" if decision == "approved" else "warning",
            url=reverse("my_requests"),
        )
        if decision == "approved" and kind == "expense":
            messages.success(request, "Approved. This does not record an expense: add it under Expenses if it should count.")
        else:
            messages.success(request, f"Marked as {decision}.")
        return redirect("team_requests")


class TaskAssignView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, FormView):
    required_permission = Perm.TASKS_ASSIGN
    form_class = TaskAssignForm
    template_name = "accounts/self_service/task_assign.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.request.organization
        return kwargs

    def form_valid(self, form):
        task = form.save(created_by=self.request.user)
        notify_user(task.membership.user, "New task", task.title, level="info", url=reverse("self_service"))
        messages.success(self.request, f"Task assigned to {task.membership.user.username}.")
        return redirect("task_assign")


def _parse_time(value):
    try:
        return datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError):
        return None


class AttendanceDayView(LoginRequiredMixin, PermissionRequiredMixin, OrganizationMixin, View):
    """Record one day's attendance for every active team member on one page (?date=YYYY-MM-DD)."""

    required_permission = Perm.ATTENDANCE_MANAGE
    template_name = "accounts/self_service/attendance_day.html"

    def _day(self, request):
        try:
            day = datetime.strptime(request.GET.get("date") or request.POST.get("date") or "", "%Y-%m-%d").date()
        except ValueError:
            return timezone.localdate()
        return min(day, timezone.localdate())          # no attendance for the future

    def _members(self, request):
        return Membership.objects.filter(organization=request.organization, is_active=True).select_related("user")

    def get(self, request):
        day = self._day(request)
        members = self._members(request)
        existing = {r.membership_id: r for r in AttendanceRecord.objects.filter(membership__in=members, date=day)}
        rows = [{"membership": m, "record": existing.get(m.pk)} for m in members]
        return render(request, self.template_name, {"day": day, "rows": rows, "statuses": AttendanceRecord.STATUS_CHOICES})

    @transaction.atomic
    def post(self, request):
        day, valid = self._day(request), dict(AttendanceRecord.STATUS_CHOICES)
        saved = 0
        for member in self._members(request):
            status = request.POST.get(f"status_{member.pk}")
            if status not in valid:
                continue                                  # blank = leave as is
            AttendanceRecord.objects.update_or_create(
                membership=member, date=day,
                defaults={
                    "status": status, "check_in": _parse_time(request.POST.get(f"in_{member.pk}")),
                    "check_out": _parse_time(request.POST.get(f"out_{member.pk}")),
                    "notes": request.POST.get(f"notes_{member.pk}", "")[:500],
                },
            )
            saved += 1
        messages.success(request, f"Saved attendance for {saved} person(s) on {day:%d %b %Y}.")
        return redirect(f"{reverse('team_attendance')}?date={day.isoformat()}")
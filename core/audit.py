"""
The audit log service (SRS ADM-03).

Most entries are written automatically by core/audit_signals.py. Views only need:

    from core.audit import record, AuditedExportMixin
    record(AuditAction.IMPORT, request=request, summary="Products CSV: 12 created")

Design:
  * Who/where come from a request-scoped context set by AuditContextMiddleware,
    so signal handlers know the actor and IP without a request argument.
  * record() writes inside a SAVEPOINT and never raises. A failed audit write
    must not break the action, and must not poison a PostgreSQL transaction.
  * Entries are written in the same transaction as the action, so a rolled-back
    action leaves no entry.
  * system=True: the change was made by the platform (a lazy status change, a
    job), not by whoever's request happened to trigger it.
"""
import ipaddress
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from .models import AuditAction, AuditLog  # noqa: F401  (AuditAction re-exported)

logger = logging.getLogger(__name__)


# =============================================================================
# Request context
# =============================================================================

@dataclass(frozen=True)
class AuditContext:
    actor: object            # the User, or None
    ip: str | None
    organization_id: int | None


_context: ContextVar = ContextVar("audit_context", default=None)


def set_context(actor, ip, organization_id):
    return _context.set(AuditContext(actor, ip, organization_id))


def reset_context(token):
    _context.reset(token)


def current_context():
    return _context.get()


def client_ip(request):
    """
    The caller's IP. Behind our own nginx REMOTE_ADDR is nginx itself, so with
    TRUST_PROXY_HEADERS on we take the LAST X-Forwarded-For entry (the one nginx
    appended). Earlier entries can be forged by the client.
    """
    candidate = request.META.get("REMOTE_ADDR")
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = forwarded.split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except (ValueError, TypeError):
        return None


# =============================================================================
# record()
# =============================================================================

def _label(user):
    if user is None:
        return ""
    return (getattr(user, "email", "") or user.get_username() or "")[:120]


def record(action, *, request=None, actor=None, actor_label="", organization=None,
           target=None, target_type="", target_id="", summary="", changes=None, system=False):
    """
    Write one audit entry. Returns it, or None if writing failed (logged).

    actor        defaults to the request user, then the context actor (unless system=True)
    organization instance or id; defaults to the target's, the request's, then the context's
    target       a model instance: fills target_type / target_id
    changes      small JSON-able dict (before/after); Decimals and dates are stringified
    """
    try:
        ctx = None if system else current_context()

        if actor is None and not system:
            user = getattr(request, "user", None)
            if user is not None and user.is_authenticated:
                actor = user
            elif ctx is not None:
                actor = ctx.actor

        org_id = getattr(organization, "pk", organization)
        if org_id is None and target is not None:
            org_id = getattr(target, "organization_id", None)
        if org_id is None and request is not None:
            org_id = getattr(getattr(request, "organization", None), "pk", None)
        if org_id is None and ctx is not None:
            org_id = ctx.organization_id

        if request is not None:
            ip = client_ip(request)
        else:
            ip = ctx.ip if ctx is not None else None

        if target is not None:
            target_type = target_type or target._meta.model_name
            target_id = target_id or str(target.pk)

        with transaction.atomic():      # savepoint: a failure here cannot poison the caller
            return AuditLog.objects.create(
                organization_id=org_id,
                actor=actor,
                actor_label=actor_label[:120] or (_label(actor) if actor else "system"),
                action=action,
                target_type=target_type[:50],
                target_id=str(target_id)[:40],
                summary=summary[:255],
                changes=json.loads(json.dumps(changes or {}, default=str)),
                ip_address=ip,
            )
    except Exception:
        logger.exception("Could not write audit entry %s", action)
        return None


# =============================================================================
# Exports
# =============================================================================

class AuditedExportMixin:
    """
    Logs a successful download. Place it AFTER the access mixins, so refused
    requests are not logged as exports:

        class ExportProfitLossPDFView(ReportMixin, AuditedExportMixin, View):
            audit_export_label = "Profit & Loss (PDF)"
    """

    audit_export_label = "Data export"

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if request.method == "GET" and getattr(response, "status_code", 0) == 200:
            record(
                AuditAction.EXPORT, request=request,
                summary=f"Exported: {self.audit_export_label}",
                changes={"query": request.GET.urlencode()[:200]},
            )
        return response
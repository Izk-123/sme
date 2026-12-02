"""
Payment views.

Security:
  * The callback is a redirect, not proof: it re-verifies with the gateway.
  * Both webhooks FAIL CLOSED: no secret configured, no signature, or a wrong
    signature = rejected. Logs never contain customer messages or tokens.
  * Starting a checkout is POST-only (CSRF protected).
"""
import hashlib
import hmac
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from core.permissions import OrganizationMixin, RoleRequiredMixin
from subscriptions import conf
from subscriptions.models import SubscriptionPlan
from subscriptions.services import get_subscription

from .services import get_gateway, start_subscription_checkout, verify_and_apply

logger = logging.getLogger(__name__)


class InitiateSubscriptionCheckoutView(LoginRequiredMixin, RoleRequiredMixin, OrganizationMixin, View):
    """POST plan + period to start a paid checkout. (The Upgrade page posts here too.)"""

    allowed_roles = ["owner"]

    def post(self, request):
        organization = self.get_organization()
        plan = get_object_or_404(SubscriptionPlan, pk=request.POST.get("plan"), is_active=True)
        period = request.POST.get("period", "monthly")
        if period not in conf.PERIOD_DAYS or plan.is_free:
            return HttpResponseBadRequest("Invalid plan or period.")
        try:
            url = start_subscription_checkout(get_subscription(organization), plan, period)
        except Exception:
            logger.exception("Failed to start checkout for organization %s", organization.pk)
            messages.error(request, "Couldn't start checkout right now. Please try again shortly.")
            return redirect("upgrade_plan")
        return redirect(url)


class PaymentCallbackView(View):
    """Where the browser lands after paying. A redirect proves nothing: we verify."""

    def get(self, request):
        tx_ref = request.GET.get("tx_ref")
        if not tx_ref:
            return HttpResponseBadRequest("Missing tx_ref")

        try:
            tx = verify_and_apply(tx_ref)
        except Exception:
            logger.exception("Could not verify payment %s", tx_ref)
            messages.warning(
                request,
                "We're still confirming your payment. Your plan will update shortly. "
                "If it doesn't, please contact support.",
            )
            return redirect("subscription_detail")

        if tx is None:
            messages.error(request, "We couldn't find that payment.")
        elif tx.status == "success":
            messages.success(request, f"Payment received. You're now on the {tx.plan.name} plan.")
        elif tx.status == "pending":
            messages.info(request, "Your payment is still being processed. Your plan will "
                                   "update as soon as it is confirmed.")
        else:
            messages.error(request, "That payment didn't go through. You can try again.")
        return redirect("subscription_detail")


class PaymentReturnView(View):
    """Customer cancelled on the hosted page. Nothing to verify."""

    def get(self, request):
        messages.info(request, "Checkout was cancelled. No payment was made.")
        return redirect("upgrade_plan")


@method_decorator(csrf_exempt, name="dispatch")
class PayChanguWebhookView(View):
    """
    CSRF-exempt because PayChangu can't send a token; safe because the HMAC of the
    RAW body is verified first. 200 once the signature passes. If verification
    itself raises (gateway down) we return 5xx ON PURPOSE so PayChangu retries.
    """

    def post(self, request):
        if not get_gateway().verify_webhook_signature(request.body, request.headers.get("Signature")):
            logger.warning("Rejected PayChangu webhook with invalid signature")
            return HttpResponse(status=400)

        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            payload = {}

        tx_ref = payload.get("tx_ref") or payload.get("reference")
        if tx_ref:
            logger.info("PayChangu webhook for %s", tx_ref)   # never log the payload
            verify_and_apply(tx_ref)
        else:
            logger.warning("PayChangu webhook had a valid signature but no tx_ref")
        return HttpResponse(status=200)


@method_decorator(csrf_exempt, name="dispatch")
class WhatsAppWebhookView(View):
    """
    Meta's webhook. Fails closed (SDD §6): with no app secret configured, or a
    missing/wrong X-Hub-Signature-256, the request is rejected.
    NOTE (SDD §7.2): this belongs in a future messaging app, not payments.
    """

    def get(self, request):
        """Meta's one-time verification handshake."""
        expected = settings.WHATSAPP_VERIFY_TOKEN or ""
        token = request.GET.get("hub.verify_token") or ""
        challenge = request.GET.get("hub.challenge", "")

        if (request.GET.get("hub.mode") == "subscribe" and expected
                and hmac.compare_digest(token.encode(), expected.encode())):
            logger.info("WhatsApp webhook verified.")
            return HttpResponse(challenge, status=200, content_type="text/plain")

        logger.warning("WhatsApp webhook verification failed.")   # never log the token
        return HttpResponse("Forbidden", status=403)

    def post(self, request):
        secret = settings.WHATSAPP_APP_SECRET
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not secret:
            logger.error("WHATSAPP_APP_SECRET is not set; rejecting webhook.")
            return HttpResponse("Not configured", status=403)

        expected = "sha256=" + hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected.encode(), signature.encode()):
            logger.warning("WhatsApp webhook rejected: bad or missing signature.")
            return HttpResponse("Invalid signature", status=403)

        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            return HttpResponseBadRequest("Invalid JSON")

        # Customer messages are personal data: log only that something arrived.
        logger.info("WhatsApp webhook accepted (%d entries)", len(payload.get("entry", [])))

        # TODO: delivery statuses and replies (ENG-04, NOT-02).
        return JsonResponse({"status": "ok"})
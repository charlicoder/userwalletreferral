import logging

from django.conf import settings
from django.http import HttpResponseRedirect
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.exceptions import DomainError

from .models import Payment, PaymentWebhookEvent
from .payment_serializers import (
    PaymentSerializer,
    PurchaseRequestSerializer,
    VerifyRequestSerializer,
)
from .payments.base import GatewayResult, get_gateway
from .services import payments as payment_service

logger = logging.getLogger(__name__)


class PurchaseView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "transfer"

    @extend_schema(
        tags=["Coins"], request=PurchaseRequestSerializer, responses={201: PaymentSerializer},
        summary="Start buying a coin package",
        description="Returns a `checkout_url` to send the player to. Coins are credited only "
                    "after the provider confirms the payment, never from this call.")
    def post(self, request):
        ser = PurchaseRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        payment = payment_service.initiate(
            request.user, ser.validated_data["package_id"], ser.validated_data["gateway"])
        return Response(PaymentSerializer(payment).data, status=status.HTTP_201_CREATED)


class VerifyPaymentView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "transfer"

    @extend_schema(
        tags=["Coins"], request=VerifyRequestSerializer, responses=PaymentSerializer,
        summary="Check a payment with the provider",
        description="Call this when the player returns from the provider. It asks the "
                    "provider directly and credits the coins if the payment succeeded "
                    "(safe to call repeatedly).")
    def post(self, request):
        ser = VerifyRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        payment = Payment.objects.filter(pk=ser.validated_data["payment_id"],
                                         user=request.user).first()
        if payment is None:
            raise DomainError("Payment not found.", code="payment_not_found")
        payment = payment_service.verify_with_gateway(payment)
        return Response(PaymentSerializer(payment).data)


class WebhookView(APIView):
    """Providers call this. Authenticated by the provider's signature, not by a token."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes: list = []

    @extend_schema(
        tags=["Coins"], summary="Payment provider webhook (provider use only)",
        request=None,
        responses=inline_serializer("WebhookAck", {"received": serializers.BooleanField()}))
    def post(self, request, gateway):
        provider = get_gateway(gateway)
        event = provider.parse_webhook(request.headers, request.body)  # 400 if signature bad
        if event is None:
            return Response({"received": True})

        record, created = PaymentWebhookEvent.objects.get_or_create(
            gateway=gateway, gateway_event_id=event.event_id,
            defaults={"payload": {"payment": event.gateway_payment_id,
                                  "status": event.result.status}})
        if not created and record.processed_at:
            return Response({"received": True, "duplicate": True})

        payment = Payment.objects.filter(
            gateway=gateway, gateway_payment_id=event.gateway_payment_id).first()
        if payment is None:
            logger.warning("Webhook %s for unknown payment %s", event.event_id,
                           event.gateway_payment_id)
        else:
            payment_service.settle(payment.pk, event.result)
        PaymentWebhookEvent.objects.filter(pk=record.pk).update(processed_at=timezone.now())
        return Response({"received": True})


class BkashCallbackView(APIView):
    """bKash sends the customer back here after they pay (or cancel)."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    @extend_schema(tags=["Coins"], summary="bKash return URL (provider use only)",
                   responses={302: None})
    def get(self, request):
        payment_id = request.query_params.get("paymentID", "")
        payment = Payment.objects.filter(gateway="bkash", gateway_payment_id=payment_id).first()
        base = settings.FRONTEND_BASE_URL.rstrip("/")
        if payment is None:
            return HttpResponseRedirect(f"{base}/wallet?payment=unknown&status=failed")
        try:
            if request.query_params.get("status") == "success":
                gateway = get_gateway("bkash")
                payment_service.settle(payment.pk, gateway.execute(payment))
            else:
                payment_service.settle(payment.pk, GatewayResult(
                    "cancelled" if request.query_params.get("status") == "cancel" else "failed"))
        except DomainError:
            logger.exception("bKash callback failed for %s", payment.reference)
        payment.refresh_from_db()
        outcome = "success" if payment.status == Payment.Status.SUCCEEDED else payment.status
        return HttpResponseRedirect(f"{base}/wallet?payment={payment.reference}&status={outcome}")

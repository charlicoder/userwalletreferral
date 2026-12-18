from decimal import Decimal

import stripe
from django.conf import settings

from .base import (
    Checkout,
    GatewayError,
    GatewayResult,
    InvalidWebhook,
    PaymentGateway,
    WebhookEvent,
    to_minor_units,
)


def _plain(obj) -> dict:
    """Stripe SDK objects are not dicts; work with plain dicts from here on."""
    return obj.to_dict() if hasattr(obj, "to_dict") else dict(obj)


def _result(session) -> GatewayResult:
    session = _plain(session)
    paid = session.get("payment_status") == "paid"
    if paid:
        status = "succeeded"
    elif session.get("status") == "expired":
        status = "cancelled"
    else:
        status = "pending"
    total = session.get("amount_total")
    currency = (session.get("currency") or "").upper() or None
    amount = None
    if total is not None and currency:
        amount = Decimal(total) if currency in {"JPY", "KRW", "VND"} else Decimal(total) / 100
    return GatewayResult(status, amount, currency, raw={"id": session.get("id")})


class StripeGateway(PaymentGateway):
    name = "stripe"

    def __init__(self):
        self.client = stripe.StripeClient(settings.STRIPE_SECRET_KEY or "sk_not_configured")

    def create_checkout(self, payment, *, success_url, cancel_url) -> Checkout:
        try:
            session = self.client.checkout.sessions.create(params={
                "mode": "payment",
                "client_reference_id": payment.reference,
                "metadata": {"payment_reference": payment.reference},
                "success_url": success_url,
                "cancel_url": cancel_url,
                "line_items": [{
                    "quantity": 1,
                    "price_data": {
                        "currency": payment.currency.lower(),
                        "unit_amount": to_minor_units(payment.amount, payment.currency),
                        "product_data": {"name": f"{payment.purchased_coins} coins"},
                    },
                }],
            }, options={"idempotency_key": payment.reference})
        except stripe.StripeError as exc:
            raise GatewayError() from exc
        return Checkout(session.id, session.url)

    def verify(self, payment) -> GatewayResult:
        try:
            session = self.client.checkout.sessions.retrieve(payment.gateway_payment_id)
        except stripe.StripeError as exc:
            raise GatewayError() from exc
        return _result(session)

    def parse_webhook(self, headers, body: bytes) -> WebhookEvent | None:
        try:
            event = stripe.Webhook.construct_event(
                body, headers.get("Stripe-Signature", ""), settings.STRIPE_WEBHOOK_SECRET)
        except (ValueError, stripe.SignatureVerificationError) as exc:
            raise InvalidWebhook() from exc
        event = _plain(event)
        kind, session = event["type"], event["data"]["object"]
        if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            result = _result(session)
        elif kind == "checkout.session.async_payment_failed":
            result = GatewayResult("failed", raw={"id": session.get("id")})
        elif kind == "checkout.session.expired":
            result = GatewayResult("cancelled", raw={"id": session.get("id")})
        else:
            return None
        return WebhookEvent(event["id"], session["id"], result)

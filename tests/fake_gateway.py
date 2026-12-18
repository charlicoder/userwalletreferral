import json
from decimal import Decimal

from apps.coins.payments.base import (
    Checkout,
    GatewayResult,
    InvalidWebhook,
    PaymentGateway,
    WebhookEvent,
)


class FakeGateway(PaymentGateway):
    """Stands in for a provider. Tests set what it will say with FakeGateway.answer."""

    name = "fake"
    answer = GatewayResult("pending")

    def create_checkout(self, payment, *, success_url, cancel_url):
        return Checkout(f"fake_{payment.reference}", f"https://pay.example/{payment.reference}")

    def verify(self, payment):
        return FakeGateway.answer

    def parse_webhook(self, headers, body):
        if headers.get("X-Fake-Signature") != "ok":
            raise InvalidWebhook()
        data = json.loads(body)
        if data.get("ignore"):
            return None
        amount = Decimal(data["amount"]) if "amount" in data else None
        return WebhookEvent(data["event_id"], data["payment"],
                            GatewayResult(data["status"], amount, data.get("currency")))

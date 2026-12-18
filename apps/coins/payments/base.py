"""The contract every payment provider implements. The rest of the system never imports a
specific gateway: it asks the registry for one by name."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.utils.module_loading import import_string

from apps.core.exceptions import DomainError

ZERO_DECIMAL = {"BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "UGX",
                "VND", "VUV", "XAF", "XOF", "XPF"}


class GatewayError(DomainError):
    status_code = 502
    default_code = "gateway_error"
    default_detail = "The payment provider could not be reached. Please try again."


class InvalidWebhook(DomainError):
    default_code = "invalid_webhook"
    default_detail = "Webhook signature could not be verified."


@dataclass
class Checkout:
    gateway_payment_id: str
    redirect_url: str


@dataclass
class GatewayResult:
    """What the provider says about a payment right now."""

    status: str  # "succeeded" | "pending" | "failed" | "cancelled"
    amount: Decimal | None = None
    currency: str | None = None
    raw: dict = field(default_factory=dict)


@dataclass
class WebhookEvent:
    event_id: str
    gateway_payment_id: str
    result: GatewayResult


def to_minor_units(amount: Decimal, currency: str) -> int:
    return int(amount) if currency.upper() in ZERO_DECIMAL else int(amount * 100)


class PaymentGateway(ABC):
    name: str
    currencies: set[str] | None = None  # None = any

    def supports(self, currency: str) -> bool:
        return self.currencies is None or currency.upper() in self.currencies

    @abstractmethod
    def create_checkout(self, payment, *, success_url: str, cancel_url: str) -> Checkout: ...

    @abstractmethod
    def verify(self, payment) -> GatewayResult:
        """Ask the provider directly (server-side) for the payment's status."""

    def parse_webhook(self, headers, body: bytes) -> WebhookEvent | None:
        """Verify the signature and return the event, or None for events we ignore."""
        raise InvalidWebhook("This gateway does not send webhooks.")


def get_gateway(name: str) -> PaymentGateway:
    try:
        path = settings.PAYMENT_GATEWAYS[name]
    except KeyError as exc:
        raise DomainError("Unknown payment gateway.", code="unknown_gateway") from exc
    return import_string(path)()

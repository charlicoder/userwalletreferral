"""bKash tokenized checkout. Flow: grant token -> create payment -> customer pays on bKash ->
bKash redirects to our callback -> we execute and query the payment server-side."""

from decimal import Decimal

import requests
from django.conf import settings

from .base import Checkout, GatewayError, GatewayResult, PaymentGateway

TIMEOUT = 15


class BkashGateway(PaymentGateway):
    name = "bkash"
    currencies = {"BDT"}

    def _post(self, path: str, body: dict, token: str | None = None) -> dict:
        base = settings.BKASH_BASE_URL.rstrip("/")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers.update({"Authorization": token, "X-APP-Key": settings.BKASH_APP_KEY})
        else:
            headers.update({"username": settings.BKASH_USERNAME,
                            "password": settings.BKASH_PASSWORD})
        try:
            response = requests.post(f"{base}{path}", json=body, headers=headers, timeout=TIMEOUT)
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise GatewayError() from exc
        return data

    def _token(self) -> str:
        data = self._post("/tokenized/checkout/token/grant", {
            "app_key": settings.BKASH_APP_KEY, "app_secret": settings.BKASH_APP_SECRET})
        token = data.get("id_token")
        if not token:
            raise GatewayError()
        return token

    def create_checkout(self, payment, *, success_url, cancel_url) -> Checkout:
        data = self._post("/tokenized/checkout/create", {
            "mode": "0011",
            "payerReference": str(payment.user_id),
            "callbackURL": f"{settings.API_PUBLIC_URL.rstrip('/')}"
                           "/users/api/v1/payments/bkash/callback/",
            "amount": f"{payment.amount:.2f}",
            "currency": "BDT",
            "intent": "sale",
            "merchantInvoiceNumber": payment.reference,
        }, token=self._token())
        if data.get("statusCode") != "0000" or not data.get("paymentID"):
            raise GatewayError()
        return Checkout(data["paymentID"], data["bkashURL"])

    def verify(self, payment) -> GatewayResult:
        token = self._token()
        pid = payment.gateway_payment_id
        status = self._post("/tokenized/checkout/payment/status", {"paymentID": pid}, token)
        state = status.get("transactionStatus")
        if state == "Completed" and status.get("statusCode") in ("0000", None):
            return GatewayResult("succeeded", Decimal(str(status.get("amount", "0"))),
                                 status.get("currency", "BDT"), raw={"trxID": status.get("trxID")})
        if state in ("Failed", "Cancelled", "Expired"):
            return GatewayResult("failed" if state == "Failed" else "cancelled")
        return GatewayResult("pending")

    def execute(self, payment) -> GatewayResult:
        """Called from the callback after the customer approved: completes the payment."""
        data = self._post("/tokenized/checkout/execute",
                          {"paymentID": payment.gateway_payment_id}, self._token())
        if data.get("statusCode") == "0000" and data.get("transactionStatus") == "Completed":
            return GatewayResult("succeeded", Decimal(str(data.get("amount", "0"))),
                                 data.get("currency", "BDT"), raw={"trxID": data.get("trxID")})
        return self.verify(payment)  # already executed, or failed: ask for the final state

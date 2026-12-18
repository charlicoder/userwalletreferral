"""Buying coins: start a checkout, then credit the wallet exactly once after the provider
confirms payment. Webhooks, redirects and the periodic reconciliation all end up in settle()."""

import logging
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status

from apps.core.exceptions import DomainError

from ..models import CoinPackage, Payment
from ..payments.base import GatewayResult, get_gateway
from . import ledger
from .ledger import CREDIT, DEBIT, Leg

logger = logging.getLogger(__name__)

FINAL = {Payment.Status.SUCCEEDED, Payment.Status.FAILED, Payment.Status.CANCELLED}


class PackageUnavailable(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "package_unavailable"
    default_detail = "That package is not available."


def available_packages(user):
    now = timezone.now()
    country = (user.profile.country or "").upper()
    countries = Q(countries=[]) | (Q(countries__contains=[country]) if country else Q(pk=None))
    return CoinPackage.objects.filter(is_active=True).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=now),
        Q(valid_until__isnull=True) | Q(valid_until__gte=now)).filter(countries)


def initiate(user, package_id, gateway_name: str) -> Payment:
    package = available_packages(user).filter(pk=package_id).first()
    if package is None:
        raise PackageUnavailable()
    gateway = get_gateway(gateway_name)
    if not gateway.supports(package.currency):
        raise DomainError(f"{gateway_name} cannot take {package.currency} payments.",
                          code="gateway_unsupported_currency")
    payment = Payment.objects.create(
        reference=f"PAY-{secrets.token_hex(8).upper()}", user=user, package=package,
        purchased_coins=package.purchased_coins, bonus_coins=package.bonus_coins,
        amount=package.price_amount, currency=package.currency, gateway=gateway_name)
    base = settings.FRONTEND_BASE_URL.rstrip("/")
    try:
        checkout = gateway.create_checkout(
            payment, success_url=f"{base}/wallet?payment={payment.reference}&status=success",
            cancel_url=f"{base}/wallet?payment={payment.reference}&status=cancelled")
    except DomainError:
        payment.status = Payment.Status.FAILED
        payment.save(update_fields=["status", "updated_at"])
        raise
    payment.gateway_payment_id = checkout.gateway_payment_id
    payment.status = Payment.Status.PENDING
    payment.save(update_fields=["gateway_payment_id", "status", "updated_at"])
    payment.checkout_url = checkout.redirect_url  # not stored: returned to the caller once
    return payment


def settle(payment_id, result: GatewayResult) -> Payment:
    """Apply what the provider said. Safe to call any number of times, from any source."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status == Payment.Status.SUCCEEDED or result.status == "pending":
            return payment
        payment.raw_last_event = result.raw or {}

        if result.status == "succeeded":
            if _mismatch(payment, result):
                logger.error("Payment %s amount mismatch: expected %s %s, gateway said %s %s",
                             payment.reference, payment.amount, payment.currency,
                             result.amount, result.currency)
                # money was taken but does not match the package: staff must look at it
                payment.status = Payment.Status.DISPUTED
                payment.raw_last_event = {**payment.raw_last_event, "error": "amount_mismatch"}
                payment.save(update_fields=["status", "raw_last_event", "updated_at"])
                return payment
            posted = _credit_coins(payment)
            payment.status = Payment.Status.SUCCEEDED
            payment.succeeded_at = timezone.now()
            payment.journal_transaction = posted.transaction
            payment.save(update_fields=["status", "succeeded_at", "journal_transaction",
                                        "raw_last_event", "updated_at"])
            transaction.on_commit(lambda: _after_success(payment.pk))
        elif payment.status not in FINAL:
            payment.status = (Payment.Status.CANCELLED if result.status == "cancelled"
                              else Payment.Status.FAILED)
            payment.save(update_fields=["status", "raw_last_event", "updated_at"])
        return payment


def _mismatch(payment: Payment, result: GatewayResult) -> bool:
    if result.amount is not None and Decimal(result.amount) != Decimal(payment.amount):
        return True
    return bool(result.currency) and result.currency.upper() != payment.currency.upper()


def _credit_coins(payment: Payment):
    """One balanced journal transaction: coins bought go to purchased, the package bonus to
    promotional, both traceable to this payment."""
    user = payment.user
    legs = [
        Leg(ledger.system_account(f"system:payments:{payment.gateway}"), DEBIT,
            payment.purchased_coins),
        Leg(ledger.user_account(user.pk, "purchased"), CREDIT, payment.purchased_coins),
    ]
    if payment.bonus_coins:
        legs += [
            Leg(ledger.system_account("system:promo:package_bonus"), DEBIT, payment.bonus_coins),
            Leg(ledger.user_account(user.pk, "promotional"), CREDIT, payment.bonus_coins),
        ]
    return ledger.apply(
        kind="purchase", legs=legs, lock_users=[user.pk], user=user,
        idempotency_scope="payment", idempotency_key=str(payment.pk),
        reference_type="payment", reference_id=payment.reference,
        description=f"Coin purchase {payment.reference}",
        metadata={"gateway": payment.gateway, "bonus_coins": payment.bonus_coins})


def _after_success(payment_id) -> None:
    """Work that must not undo a successful payment if it fails (it is retried by reconcile)."""
    from apps.referrals.services import pay_purchase_commission

    try:
        pay_purchase_commission(Payment.objects.select_related("user").get(pk=payment_id))
    except Exception:  # noqa: BLE001
        logger.exception("Referral commission failed for payment %s", payment_id)


def verify_with_gateway(payment: Payment) -> Payment:
    """Ask the provider for the status and apply it (used by the verify endpoint, bKash
    callback and reconciliation)."""
    if payment.status in FINAL:
        return payment
    return settle(payment.pk, get_gateway(payment.gateway).verify(payment))

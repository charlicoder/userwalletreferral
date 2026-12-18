"""Periodic jobs (Celery beat): catch payments whose webhook never arrived, and check that
every wallet still matches the ledger."""

import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from .models import Payment, Wallet
from .services import payments as payment_service
from .services.reconcile import check_wallet

logger = logging.getLogger(__name__)


@shared_task
def reconcile_payments(older_than_minutes: int = 10, limit: int = 200) -> dict:
    """Ask the provider about payments still pending after a while and settle them."""
    cutoff = timezone.now() - timedelta(minutes=older_than_minutes)
    stuck = Payment.objects.filter(
        status__in=[Payment.Status.PENDING], created_at__lte=cutoff,
        created_at__gte=timezone.now() - timedelta(days=3),
    ).order_by("created_at")[:limit]
    done = errors = 0
    for payment in stuck:
        try:
            payment_service.verify_with_gateway(payment)
            done += 1
        except Exception:  # noqa: BLE001 - one bad payment must not stop the rest
            errors += 1
            logger.exception("Could not reconcile payment %s", payment.reference)

    # A successful payment whose referral commission failed after the coins were credited.
    from apps.referrals.services import pay_purchase_commission

    for payment in Payment.objects.filter(
            status=Payment.Status.SUCCEEDED, user__referred_by__isnull=False,
            referral_rewards__isnull=True, succeeded_at__gte=timezone.now() - timedelta(days=3)
    ).select_related("user")[:limit]:
        try:
            pay_purchase_commission(payment)
        except Exception:  # noqa: BLE001
            logger.exception("Commission retry failed for %s", payment.reference)
    return {"checked": done, "errors": errors}


@shared_task
def reconcile_wallets(batch: int = 2000) -> dict:
    """Compare cached balances with the ledger. Drift is reported, never auto-fixed."""
    drift = {}
    checked = 0
    for wallet in Wallet.objects.order_by("pk").iterator(chunk_size=batch):
        checked += 1
        problems = check_wallet(wallet)
        if problems:
            drift[str(wallet.user_id)] = problems
            logger.error("WALLET DRIFT user=%s %s", wallet.user_id, problems)
    return {"checked": checked, "drift": drift}

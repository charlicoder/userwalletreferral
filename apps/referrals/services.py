"""Referral codes, tracking and rewards. Coins are paid through the COINS wallet service."""

import logging
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.coins.services import wallet

from .models import Referral, ReferralCode, ReferralReward, ReferralSettings

logger = logging.getLogger(__name__)

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
CODE_LENGTH = 8
MAX_REFERRALS_PER_IP_PER_DAY = 3
REFERRAL_SOURCE = "system:promo:referral"


def ensure_code(user) -> ReferralCode:
    existing = ReferralCode.objects.filter(user=user).first()
    if existing:
        return existing
    for _ in range(10):
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        try:
            with transaction.atomic():
                return ReferralCode.objects.create(user=user, code=code)
        except IntegrityError:
            existing = ReferralCode.objects.filter(user=user).first()
            if existing:  # a parallel request created it
                return existing
    raise RuntimeError("Could not generate a unique referral code.")


def track_registration(user, code: str | None, ip: str | None, fingerprint: str) -> Referral | None:
    """Link a new user to the referrer who owns `code` (unknown codes are ignored)."""
    if not code:
        return None
    owner = ReferralCode.objects.select_related("user").filter(code=code.upper()).first()
    if owner is None or owner.user_id == user.pk:
        return None

    flags: dict = {}
    since = timezone.now() - timedelta(days=1)
    recent = Referral.objects.filter(referrer=owner.user, created_at__gte=since)
    if ip:
        same_ip = recent.filter(signup_ip=ip).count()
        if same_ip >= MAX_REFERRALS_PER_IP_PER_DAY:
            flags["same_ip"] = same_ip + 1
    if fingerprint and recent.filter(device_fingerprint=fingerprint).exists():
        flags["same_device"] = True
    return Referral.objects.create(
        referrer=owner.user, referred=user, signup_ip=ip, device_fingerprint=fingerprint,
        fraud_flags=flags,
        review_status=Referral.Review.PENDING if flags else Referral.Review.NONE,
    )


def qualify(user) -> ReferralReward | None:
    """The referred user verified their account: mark the referral and pay the signup bonus."""
    referral = Referral.objects.select_related("referrer").filter(referred=user).first()
    if referral is None:
        return None
    if referral.status == Referral.Status.REGISTERED:
        referral.status = Referral.Status.QUALIFIED
        referral.qualified_at = timezone.now()
        referral.save(update_fields=["status", "qualified_at", "updated_at"])
    return reward_registration(referral)


def reward_registration(referral: Referral) -> ReferralReward | None:
    """Pay the registration bonus once. Held back while a fraud review is open."""
    cfg = ReferralSettings.load()
    if not cfg.is_active or cfg.registration_bonus <= 0:
        return None
    if referral.status != Referral.Status.QUALIFIED:
        return None
    if referral.review_status in (Referral.Review.PENDING, Referral.Review.REJECTED):
        return None
    with transaction.atomic():
        posted = wallet.credit(
            referral.referrer, "promotional", cfg.registration_bonus, source=REFERRAL_SOURCE,
            kind="referral_bonus", idempotency_scope="referral",
            idempotency_key=f"registration:{referral.pk}", reference_type="referral",
            reference_id=str(referral.pk), description="Referral signup bonus")
        reward, _ = ReferralReward.objects.get_or_create(
            referral=referral, kind=ReferralReward.Kind.REGISTRATION,
            defaults={"amount": cfg.registration_bonus, "journal_transaction": posted.transaction})
        return reward

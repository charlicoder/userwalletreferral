from django.dispatch import receiver

from apps.users.signals import user_registered, user_verified

from . import services
from .models import ReferralSettings


@receiver(user_registered)
def on_user_registered(sender, user, referral_code=None, ip=None, fingerprint="", **kwargs):
    services.ensure_code(user)
    referral = services.track_registration(user, referral_code, ip, fingerprint)
    if referral and not ReferralSettings.load().require_verification:
        services.qualify(user)


@receiver(user_verified)
def on_user_verified(sender, user, **kwargs):
    services.qualify(user)



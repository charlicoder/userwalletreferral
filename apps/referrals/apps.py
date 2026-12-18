from django.apps import AppConfig


class ReferralsConfig(AppConfig):
    name = "apps.referrals"
    label = "referrals"
    verbose_name = "REFERRAL"

    def ready(self):
        from . import receivers  # noqa: F401

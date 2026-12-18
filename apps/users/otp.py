"""One-time code delivery for mobile numbers.

Twilio Verify generates, sends and checks the code in production. The local backend keeps
codes in the cache and prints them to the log, so development works without Twilio.
"""

import hmac
import logging
import secrets

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


class OTPBackend:
    def start(self, target: str) -> None:
        raise NotImplementedError

    def check(self, target: str, code: str) -> bool:
        raise NotImplementedError


class TwilioVerifyBackend(OTPBackend):
    def _service(self):
        from twilio.rest import Client

        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
        return client.verify.v2.services(settings.TWILIO_VERIFY_SERVICE_SID)

    def start(self, target: str) -> None:
        self._service().verifications.create(to=target, channel="sms")

    def check(self, target: str, code: str) -> bool:
        from twilio.base.exceptions import TwilioRestException

        try:
            result = self._service().verification_checks.create(to=target, code=code)
        except TwilioRestException as exc:
            if exc.status == 404:  # expired or already used
                return False
            raise
        return result.status == "approved"


class LocalBackend(OTPBackend):
    """Development and tests only."""

    @staticmethod
    def _key(target: str) -> str:
        return f"local-otp:{target}"

    def start(self, target: str) -> None:
        code = f"{secrets.randbelow(10**6):06d}"
        cache.set(self._key(target), code, settings.OTP_TTL_SECONDS)
        logger.warning("LOCAL OTP for %s is %s", target, code)

    def check(self, target: str, code: str) -> bool:
        expected = cache.get(self._key(target))
        return bool(expected) and hmac.compare_digest(expected, code)

    @classmethod
    def last_code(cls, target: str) -> str | None:
        return cache.get(cls._key(target))


def get_backend() -> OTPBackend:
    if settings.OTP_BACKEND:
        return import_string(settings.OTP_BACKEND)()
    if settings.TWILIO_VERIFY_SERVICE_SID and settings.TWILIO_AUTH_TOKEN:
        return TwilioVerifyBackend()
    if settings.DEBUG:
        return LocalBackend()
    raise ImproperlyConfigured("Configure Twilio Verify (TWILIO_*) to send SMS codes.")

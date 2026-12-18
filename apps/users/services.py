"""Registration, verification, login, social login and password reset."""

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

import phonenumbers
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken
from social_django.models import UserSocialAuth

from apps.core.exceptions import ConflictError, DomainError

from . import otp, security, social
from .models import Profile, User, VerificationAttempt
from .signals import user_registered, user_verified

logger = logging.getLogger(__name__)
Channel = VerificationAttempt.Channel
Purpose = VerificationAttempt.Purpose

_DUMMY_HASH = make_password("not-a-real-password")  # equalises timing for unknown accounts


class InvalidCredentials(DomainError):
    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "invalid_credentials"
    default_detail = "Incorrect email, mobile number or password."


class AccountProblem(DomainError):
    status_code = status.HTTP_403_FORBIDDEN


class CodeError(DomainError):
    default_code = "invalid_code"
    default_detail = "The code is incorrect."


# ---------------------------------------------------------------- identifiers


def parse_identifier(value: str) -> tuple[str, str]:
    """Returns ("email", lowercased address) or ("mobile", E.164 number)."""
    value = (value or "").strip()
    if "@" in value:
        return "email", value.lower()
    try:
        number = phonenumbers.parse(value, None)
    except phonenumbers.NumberParseException as exc:
        raise DomainError("Enter an email address or a mobile number with its country code "
                          "(for example +8801712345678).", code="invalid_identifier") from exc
    if not phonenumbers.is_valid_number(number):
        raise DomainError("That mobile number is not valid.", code="invalid_identifier")
    return "mobile", phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def find_user(identifier: str) -> User | None:
    kind, value = parse_identifier(identifier)
    return User.objects.filter(**{kind: value}).first()


def mask(kind: str, value: str) -> str:
    if kind == "email":
        name, _, domain = value.partition("@")
        return f"{name[:1]}***@{domain}"
    return f"{value[:4]}****{value[-2:]}"


# ---------------------------------------------------------------- verification codes


def _hash_code(target: str, code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"{target}:{code}".encode(),
                    hashlib.sha256).hexdigest()


def start_verification(*, user, kind: str, target: str, purpose: str) -> VerificationAttempt:
    """Send a code to `target`. Resends are rate limited per target and purpose."""
    recent = VerificationAttempt.objects.filter(
        target=target, purpose=purpose,
        created_at__gte=timezone.now() - timedelta(seconds=settings.OTP_RESEND_COOLDOWN_SECONDS),
    ).exists()
    if recent:
        raise DomainError("Please wait a moment before requesting another code.",
                          code="otp_cooldown")
    channel = Channel.EMAIL if kind == "email" else Channel.SMS
    VerificationAttempt.objects.filter(
        target=target, purpose=purpose, status=VerificationAttempt.Status.PENDING
    ).update(status=VerificationAttempt.Status.EXPIRED)

    code_hash = ""
    code = ""
    if channel == Channel.EMAIL:
        code = f"{secrets.randbelow(10**6):06d}"
        code_hash = _hash_code(target, code)
    attempt = VerificationAttempt.objects.create(
        user=user, channel=channel, target=target, purpose=purpose, code_hash=code_hash,
        max_attempts=settings.OTP_MAX_ATTEMPTS,
        expires_at=timezone.now() + timedelta(seconds=settings.OTP_TTL_SECONDS),
    )
    if channel == Channel.EMAIL:
        send_mail(
            "Your verification code",
            f"Your code is {code}. It expires in {settings.OTP_TTL_SECONDS // 60} minutes. "
            "If you did not ask for it, ignore this email.",
            None, [target],
        )
    else:
        otp.get_backend().start(target)
    return attempt


def check_verification(*, target: str, purpose: str, code: str) -> VerificationAttempt:
    attempt = (
        VerificationAttempt.objects.filter(
            target=target, purpose=purpose, status=VerificationAttempt.Status.PENDING)
        .order_by("-created_at").first()
    )
    if attempt is None:
        raise CodeError("Request a new code first.", code="no_pending_code")
    if attempt.expires_at < timezone.now():
        attempt.status = VerificationAttempt.Status.EXPIRED
        attempt.save(update_fields=["status"])
        raise CodeError("The code has expired. Request a new one.", code="code_expired")

    attempt.attempts += 1
    if attempt.attempts > attempt.max_attempts:
        attempt.status = VerificationAttempt.Status.LOCKED
        attempt.save(update_fields=["attempts", "status"])
        raise CodeError("Too many wrong codes. Request a new one.", code="too_many_attempts")

    if attempt.channel == Channel.EMAIL:
        ok = hmac.compare_digest(attempt.code_hash, _hash_code(target, code))
    else:
        ok = otp.get_backend().check(target, code)
    if not ok:
        attempt.save(update_fields=["attempts"])
        raise CodeError(details={"attempts_left": attempt.max_attempts - attempt.attempts})
    attempt.status = VerificationAttempt.Status.VERIFIED
    attempt.save(update_fields=["attempts", "status"])
    return attempt


# ---------------------------------------------------------------- registration


def register(*, email=None, mobile=None, password: str, referral_code: str | None = None,
             country: str = "", ip: str | None = None, fingerprint: str = "") -> dict:
    kind, target = ("email", email.lower()) if email else ("mobile", mobile)
    try:
        with transaction.atomic():
            existing = User.objects.select_for_update().filter(**{kind: target}).first()
            if existing and (existing.is_active or existing.is_email_verified
                             or existing.is_mobile_verified):
                raise ConflictError("An account with this email or number already exists.",
                                    code="account_exists")
            if existing:  # never verified: the new sign-up replaces the old attempt
                existing.set_password(password)
                existing.save()
                user = existing
            else:
                user = User.objects.create_user(**{kind: target}, password=password)
                Profile.objects.filter(user=user).update(country=country.upper())
                user_registered.send(sender=User, user=user, referral_code=referral_code,
                                     ip=ip, fingerprint=fingerprint)
    except IntegrityError as exc:  # lost a race with a parallel registration
        raise ConflictError("An account with this email or number already exists.",
                            code="account_exists") from exc
    attempt = start_verification(user=user, kind=kind, target=target, purpose=Purpose.REGISTER)
    return {"user": user, "verification": {
        "channel": attempt.channel, "sent_to": mask(kind, target),
        "expires_in": settings.OTP_TTL_SECONDS}}


def verify(*, target: str, code: str, purpose: str) -> User:
    kind, target = parse_identifier(target)
    attempt = check_verification(target=target, purpose=purpose, code=code)
    user = attempt.user
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        if purpose == Purpose.CHANGE_CONTACT:
            if User.objects.exclude(pk=user.pk).filter(**{kind: target}).exists():
                raise ConflictError("That address is already in use.", code="account_exists")
            setattr(user, kind, target)
        setattr(user, f"is_{kind}_verified", True)
        was_active = user.is_active
        if purpose == Purpose.REGISTER:
            user.is_active = True
        user.save()
        if purpose == Purpose.REGISTER and not was_active:
            user_verified.send(sender=User, user=user, channel=kind)
    return user


# ---------------------------------------------------------------- login and tokens


def tokens_for(user: User) -> dict:
    refresh = RefreshToken.for_user(user)
    return {"access": str(refresh.access_token), "refresh": str(refresh)}


def login(*, identifier: str, password: str) -> User:
    kind, value = parse_identifier(identifier)
    security.ensure_not_locked(value)
    user = User.objects.filter(**{kind: value}).first()
    if user:
        password_ok = user.check_password(password)
    else:
        check_password(password, _DUMMY_HASH)  # spend the same time as a real check
        password_ok = False
    if not user or not password_ok:
        security.record_failure(value)
        raise InvalidCredentials()
    if not user.is_active:
        if not (user.is_email_verified or user.is_mobile_verified):
            raise AccountProblem("Verify your email or mobile number first.",
                                 code="account_not_verified")
        raise AccountProblem("This account has been deactivated.", code="account_deactivated")
    security.clear_failures(value)
    return user


def logout(refresh_token: str) -> None:
    try:
        RefreshToken(refresh_token).blacklist()
    except Exception as exc:  # noqa: BLE001 - any bad token is the same to the caller
        raise DomainError("Invalid refresh token.", code="invalid_token") from exc


def revoke_all_tokens(user: User) -> None:
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


# ---------------------------------------------------------------- social login


def social_login(*, provider: str, token: str, referral_code=None, ip=None, fingerprint="") -> User:
    profile = social.fetch_profile(provider, token)
    with transaction.atomic():
        link = UserSocialAuth.objects.select_related("user").filter(
            provider=profile.provider, uid=profile.uid).first()
        if link:
            user = link.user
        else:
            user = User.objects.filter(email=profile.email).first() if profile.email else None
            created = user is None
            if created:
                if not profile.email:
                    raise DomainError("The provider did not share an email address.",
                                      code="email_required")
                user = User.objects.create_user(
                    email=profile.email, password=None, is_active=True,
                    is_email_verified=profile.email_verified)
                Profile.objects.filter(user=user).update(
                    first_name=profile.first_name, last_name=profile.last_name)
                user_registered.send(sender=User, user=user, referral_code=referral_code,
                                     ip=ip, fingerprint=fingerprint)
            elif not profile.email_verified:
                raise DomainError("Verify your email with the provider first.",
                                  code="email_not_verified")
            else:  # proof of ownership from the provider
                user.is_email_verified = True
                if not user.is_active and not user.has_usable_password():
                    user.is_active = True
                user.save()
            UserSocialAuth.objects.create(user=user, provider=profile.provider, uid=profile.uid)
            if created and profile.email_verified:
                user_verified.send(sender=User, user=user, channel="email")
    if not user.is_active:
        raise AccountProblem("This account has been deactivated.", code="account_deactivated")
    return user


# ---------------------------------------------------------------- password reset


def request_password_reset(identifier: str) -> None:
    """Always succeeds from the caller's point of view, so accounts cannot be enumerated."""
    try:
        kind, value = parse_identifier(identifier)
    except DomainError:
        return
    user = User.objects.filter(**{kind: value}).first()
    if user and user.is_active:
        try:
            start_verification(user=user, kind=kind, target=value, purpose=Purpose.PASSWORD_RESET)
        except DomainError:
            logger.info("password reset throttled for %s", mask(kind, value))


def confirm_password_reset(*, identifier: str, code: str, new_password: str) -> None:
    kind, value = parse_identifier(identifier)
    attempt = check_verification(target=value, purpose=Purpose.PASSWORD_RESET, code=code)
    user = attempt.user
    user.set_password(new_password)
    user.save(update_fields=["password"])
    revoke_all_tokens(user)
    security.clear_failures(value)



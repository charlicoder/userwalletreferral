"""Brute-force protection for password logins, kept in the cache (Redis in production)."""

from django.conf import settings
from django.core.cache import cache

from apps.core.exceptions import DomainError


class AccountLocked(DomainError):
    status_code = 429
    default_code = "account_locked"
    default_detail = "Too many failed attempts. Try again later."


def _key(identifier: str) -> str:
    return f"login-failures:{identifier}"


def ensure_not_locked(identifier: str) -> None:
    if cache.get(_key(identifier), 0) >= settings.LOGIN_MAX_FAILURES:
        raise AccountLocked()


def record_failure(identifier: str) -> None:
    key = _key(identifier)
    if cache.add(key, 1, settings.LOGIN_LOCKOUT_SECONDS):
        return
    try:
        cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, settings.LOGIN_LOCKOUT_SECONDS)


def clear_failures(identifier: str) -> None:
    cache.delete(_key(identifier))


def client_ip(request) -> str | None:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (forwarded.split(",")[0].strip() or request.META.get("REMOTE_ADDR")) or None

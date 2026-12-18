"""Verify Google and Facebook sign-in tokens server-side and return the user's identity."""

from dataclasses import dataclass

import requests
from django.conf import settings

from apps.core.exceptions import DomainError

TIMEOUT = 5


class SocialAuthError(DomainError):
    default_code = "social_auth_failed"
    default_detail = "Could not verify the sign-in with the provider."


@dataclass(frozen=True)
class SocialProfile:
    provider: str  # python-social-auth backend name
    uid: str
    email: str | None
    email_verified: bool
    first_name: str = ""
    last_name: str = ""


def _get(url, **params):
    try:
        response = requests.get(url, params=params, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise SocialAuthError("The provider could not be reached.") from exc
    if response.status_code != 200:
        raise SocialAuthError()
    return response.json()


def _google(token: str) -> SocialProfile:
    """`token` is the Google ID token from Google Sign-In."""
    data = _get("https://oauth2.googleapis.com/tokeninfo", id_token=token)
    if not settings.SOCIAL_AUTH_GOOGLE_OAUTH2_KEY or \
            data.get("aud") != settings.SOCIAL_AUTH_GOOGLE_OAUTH2_KEY:
        raise SocialAuthError("The token was not issued for this app.")
    return SocialProfile(
        provider="google-oauth2", uid=data["sub"], email=(data.get("email") or "").lower() or None,
        email_verified=str(data.get("email_verified")).lower() == "true",
        first_name=data.get("given_name", ""), last_name=data.get("family_name", ""),
    )


def _facebook(token: str) -> SocialProfile:
    """`token` is the Facebook user access token."""
    app_id, secret = settings.SOCIAL_AUTH_FACEBOOK_KEY, settings.SOCIAL_AUTH_FACEBOOK_SECRET
    if not app_id or not secret:
        raise SocialAuthError("Facebook login is not configured.")
    check = _get("https://graph.facebook.com/debug_token", input_token=token,
                 access_token=f"{app_id}|{secret}").get("data", {})
    if not check.get("is_valid") or str(check.get("app_id")) != str(app_id):
        raise SocialAuthError("The token was not issued for this app.")
    me = _get("https://graph.facebook.com/me", fields="id,email,first_name,last_name",
              access_token=token)
    email = (me.get("email") or "").lower() or None
    # Facebook only returns emails it has confirmed.
    return SocialProfile("facebook", str(me["id"]), email, bool(email),
                         me.get("first_name", ""), me.get("last_name", ""))


PROVIDERS = {"google": _google, "facebook": _facebook}


def fetch_profile(provider: str, token: str) -> SocialProfile:
    return PROVIDERS[provider](token)

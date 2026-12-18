"""Server-to-server authentication for games: HMAC-signed requests with replay protection.

Signature = hex(HMAC_SHA256(secret, METHOD \\n PATH+QUERY \\n TIMESTAMP \\n NONCE \\n SHA256(body)))
sent as X-Game-Key, X-Game-Timestamp, X-Game-Nonce and X-Game-Signature.
"""

import hashlib
import hmac
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.throttling import SimpleRateThrottle

from .models import Game, GameCredential
from .services.games import decrypt_secret

NONCE_TTL_SECONDS = 2 * 600


@dataclass
class GamePrincipal:
    game: Game
    credential: GameCredential
    is_authenticated: bool = True

    @property
    def pk(self):
        return self.game.pk


def sign(secret: str, *, method: str, path: str, timestamp: str, nonce: str, body: bytes) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    message = f"{method.upper()}\n{path}\n{timestamp}\n{nonce}\n{body_hash}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


class GameAuthentication(BaseAuthentication):
    def authenticate_header(self, request):
        return "GameHMAC"

    def authenticate(self, request):
        key_id = request.headers.get("X-Game-Key")
        if not key_id:
            return None
        timestamp = request.headers.get("X-Game-Timestamp", "")
        nonce = request.headers.get("X-Game-Nonce", "")
        signature = request.headers.get("X-Game-Signature", "")
        if not (timestamp and nonce and signature) or len(nonce) > 64:
            raise AuthenticationFailed("Missing signature headers.", code="invalid_signature")

        credential = GameCredential.objects.select_related("game").filter(key_id=key_id).first()
        # same error for every failure below, so keys cannot be probed
        denied = AuthenticationFailed("Invalid signature.", code="invalid_signature")
        if credential is None:
            raise denied
        try:
            age = abs(time.time() - int(timestamp))
        except ValueError as exc:
            raise denied from exc
        if age > settings.GAME_SIGNATURE_MAX_AGE_SECONDS:
            raise AuthenticationFailed("The request timestamp is too old or too far ahead.",
                                       code="stale_timestamp")

        expected = sign(
            decrypt_secret(credential.secret_encrypted), method=request.method,
            path=request._request.get_full_path(), timestamp=timestamp, nonce=nonce,
            body=request._request.body)
        if not hmac.compare_digest(expected, signature):
            raise denied
        if credential.status != GameCredential.Status.ACTIVE or (
                credential.expires_at and credential.expires_at < timezone.now()):
            raise AuthenticationFailed("This API key is no longer active.", code="key_revoked")
        if credential.game.status != Game.Status.ACTIVE:
            raise PermissionDenied("This game is suspended.", code="game_suspended")
        # only a correctly signed request may use up a nonce
        if not cache.add(f"game-nonce:{key_id}:{nonce}", 1, NONCE_TTL_SECONDS):
            raise AuthenticationFailed("This request was already received.",
                                       code="replay_detected")
        if cache.add(f"game-seen:{key_id}", 1, 60):
            GameCredential.objects.filter(pk=credential.pk).update(last_used_at=timezone.now())
        return GamePrincipal(credential.game, credential), None


class HasGamePermission(BasePermission):
    """The view names the permission it needs in `required_game_permission`."""

    def has_permission(self, request, view):
        principal = request.user
        if not isinstance(principal, GamePrincipal):
            return False
        needed = getattr(view, "required_game_permission", None)
        return needed is None or needed in principal.game.permissions


class GameRateThrottle(SimpleRateThrottle):
    scope = "game"

    def get_cache_key(self, request, view):
        if not isinstance(request.user, GamePrincipal):
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.game.pk}


class GameHMACScheme(OpenApiAuthenticationExtension):
    target_class = "apps.coins.game_auth.GameAuthentication"
    name = "GameHMAC"

    def get_security_definition(self, auto_schema):
        return {
            "type": "apiKey", "in": "header", "name": "X-Game-Signature",
            "description": (
                "Server-to-server only. Send X-Game-Key, X-Game-Timestamp (unix seconds), "
                "X-Game-Nonce (unique per request) and X-Game-Signature = hex(HMAC_SHA256("
                "secret, METHOD\\nPATH?QUERY\\nTIMESTAMP\\nNONCE\\nSHA256(body)))."),
        }

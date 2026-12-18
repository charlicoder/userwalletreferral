"""Game API credentials: issue, rotate, revoke. Secrets are encrypted at rest and shown once."""

import base64
import hashlib
import secrets
from datetime import timedelta

from cryptography.fernet import Fernet
from django.conf import settings
from django.utils import timezone

from ..models import Game, GameCredential


def _fernet() -> Fernet:
    key = settings.GAME_CREDENTIAL_KEY
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest())
    return Fernet(key)


def encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def issue_key(game: Game, *, expires_at=None) -> tuple[GameCredential, str]:
    """Create a credential. The plaintext secret is returned once and never stored."""
    secret = secrets.token_urlsafe(32)
    credential = GameCredential.objects.create(
        game=game, key_id=f"gk_{secrets.token_hex(8)}", secret_encrypted=encrypt_secret(secret),
        expires_at=expires_at)
    return credential, secret


def revoke(credential: GameCredential) -> None:
    credential.status = GameCredential.Status.REVOKED
    credential.save(update_fields=["status"])


def rotate(game: Game, *, grace_hours: int = 24) -> tuple[GameCredential, str]:
    """Issue a new key. Existing active keys keep working for `grace_hours`, then expire."""
    cutoff = timezone.now() + timedelta(hours=grace_hours)
    game.credentials.filter(status=GameCredential.Status.ACTIVE).update(expires_at=cutoff)
    return issue_key(game)

from apps.coins.services import wallet as wallet_service
from apps.users.models import User


def make_user(email="user@example.com", *, wallet=True, **extra) -> User:
    user = User.objects.create_user(email=email, password="Str0ng-pass-123", is_active=True,
                                    is_email_verified=True, **extra)
    if wallet:
        wallet_service.create_wallet(user)
    return user

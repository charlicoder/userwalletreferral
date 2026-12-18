from django.dispatch import receiver

from apps.users.signals import user_registered

from .services import wallet


@receiver(user_registered)
def create_wallet_for_new_user(sender, user, **kwargs):
    """Runs inside the registration transaction, so a user never exists without a wallet."""
    wallet.create_wallet(user)

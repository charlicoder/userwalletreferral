from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.users.signals import user_registered

from .models import Game
from .services import ledger, wallet


@receiver(user_registered)
def create_wallet_for_new_user(sender, user, **kwargs):
    """Runs inside the registration transaction, so a user never exists without a wallet."""
    wallet.create_wallet(user)


@receiver(post_save, sender=Game)
def ensure_game_pool_account(sender, instance, **kwargs):
    """Each game's stakes and prizes flow through its own ledger account."""
    if instance.pool_account_id is None:
        account = ledger.system_account(f"system:game:{instance.slug}")
        Game.objects.filter(pk=instance.pk).update(pool_account=account)
        instance.pool_account = account

"""What a game may do with a player's wallet. The game's `game_reference` is the idempotency
key: sending the same reference again returns the original result and never moves coins twice."""

from django.db import transaction
from rest_framework import status

from apps.core.exceptions import DomainError
from apps.users.models import User

from ..models import Game, GameTransaction, Wallet
from . import ledger, wallet
from .errors import WalletNotFound

T = GameTransaction.Type


class PlayerUnavailable(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "user_not_found"
    default_detail = "Player not found."


class OriginalNotFound(DomainError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "original_not_found"
    default_detail = "No such transaction for this game."


class NotReversible(DomainError):
    default_code = "not_reversible"
    default_detail = "Only deducts and credits can be reversed."


def _player(user_id) -> User:
    try:
        user = User.objects.filter(pk=user_id).first()
    except (ValueError, TypeError):
        user = None
    if user is None:
        raise PlayerUnavailable()
    return user


def balance(user_id) -> Wallet:
    user = _player(user_id)
    try:
        return Wallet.objects.get(user=user)
    except Wallet.DoesNotExist as exc:
        raise WalletNotFound() from exc


def _record(game, user, posted, *, type_, reference, amount, original=None) -> tuple:
    """Create (or fetch, on a retry) the GameTransaction for a posted journal transaction."""
    breakdown = {c: abs(v) for c, v in posted.breakdown.items()}
    record, created = GameTransaction.objects.get_or_create(
        journal_transaction=posted.transaction,
        defaults={
            "game": game, "user": user, "game_reference": reference, "type": type_,
            "amount": amount, "breakdown": breakdown,
            "balance_before": posted.balance_before, "balance_after": posted.balance_after,
            "original": original, "idempotency_key": reference,
            "correlation_id": posted.transaction.correlation_id,
        })
    return record, created and posted.created


def deduct(game: Game, user_id, amount: int, reference: str, reason: str = "") -> tuple:
    user = _player(user_id)
    if not user.is_active:
        raise PlayerUnavailable("This player's account is not active.")
    with transaction.atomic():
        posted = wallet.spend(
            user, amount, destination=game.pool_account, kind="game_debit",
            idempotency_scope=f"game:{game.pk}:deduct", idempotency_key=reference,
            reference_type="game", reference_id=reference, description=reason or "Game deduct",
            req_hash=ledger.request_hash({"u": str(user.pk), "a": amount}),
            metadata={"game": game.slug})
        return _record(game, user, posted, type_=T.DEDUCT, reference=reference, amount=amount)


def credit(game: Game, user_id, amount: int, reference: str, reason: str = "",
           category: str = "winnings") -> tuple:
    user = _player(user_id)
    source = game.pool_account if category == "winnings" \
        else ledger.system_account(f"system:promo:game:{game.slug}")
    with transaction.atomic():
        posted = wallet.credit(
            user, category, amount, source=source, kind="game_credit",
            idempotency_scope=f"game:{game.pk}:credit", idempotency_key=reference,
            reference_type="game", reference_id=reference, description=reason or "Game credit",
            req_hash=ledger.request_hash({"u": str(user.pk), "a": amount, "c": category}),
            metadata={"game": game.slug})
        return _record(game, user, posted, type_=T.CREDIT, reference=reference, amount=amount)


def reverse(game: Game, original_type: str, original_reference: str, reason: str = "") -> tuple:
    original = GameTransaction.objects.select_related("journal_transaction", "user").filter(
        game=game, type=original_type, game_reference=original_reference).first()
    if original is None:
        raise OriginalNotFound()
    if original.type not in (T.DEDUCT, T.CREDIT):
        raise NotReversible()
    key = f"reverse:{original.type}:{original.game_reference}"
    with transaction.atomic():
        posted = wallet.reverse(
            original.journal_transaction, idempotency_scope=f"game:{game.pk}:reverse",
            idempotency_key=key, kind="game_reversal", reference_type="game",
            reference_id=key, description=reason or f"Reversal of {original.game_reference}")
        record, created = _record(game, original.user, posted, type_=T.REVERSE, reference=key,
                                  amount=original.amount, original=original)
        if created and original.status != GameTransaction.Status.REVERSED:
            GameTransaction.objects.filter(pk=original.pk).update(
                status=GameTransaction.Status.REVERSED)
        return record, created

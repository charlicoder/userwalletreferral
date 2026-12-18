"""Wallet operations built on ledger.apply(): create, credit, spend, transfer, reverse."""


from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.utils import timezone

from ..models import (
    JournalTransaction,
    LedgerEntry,
    SpendingPolicy,
    Transfer,
    TransferSettings,
    Wallet,
)
from . import ledger
from .errors import AlreadyReversed, IdempotencyConflict, TransferError
from .ledger import CREDIT, DEBIT, Leg, Posted

WELCOME_SOURCE = "system:promo:welcome"


def create_wallet(user) -> Wallet:
    """Create the wallet and its welcome bonus in one transaction (safe to call twice)."""
    with transaction.atomic():
        wallet, created = Wallet.objects.get_or_create(user=user)
        if created:
            bonus = SpendingPolicy.load().welcome_bonus
            if bonus:
                credit(user, "promotional", bonus, source=WELCOME_SOURCE, kind="welcome_bonus",
                       idempotency_scope="welcome", idempotency_key=str(user.pk),
                       reference_type="user", reference_id=str(user.pk),
                       description="Welcome bonus")
                wallet.refresh_from_db()
        return wallet


def credit(user, category: str, amount: int, *, source: str, kind: str, idempotency_scope: str,
           idempotency_key: str, reference_type: str = "", reference_id: str = "",
           description: str = "", metadata: dict | None = None, req_hash: str = "") -> Posted:
    """Add coins to one category, paid for by a system account (payments, promos, game pool)."""
    legs = [
        Leg(ledger.system_account(source) if isinstance(source, str) else source, DEBIT, amount),
        Leg(ledger.user_account(user.pk, category), CREDIT, amount),
    ]
    return ledger.apply(
        kind=kind, legs=legs, lock_users=[user.pk], user=user,
        idempotency_scope=idempotency_scope, idempotency_key=idempotency_key,
        reference_type=reference_type, reference_id=reference_id, description=description,
        metadata=metadata, req_hash=req_hash,
    )


def spend(user, amount: int, *, destination, kind: str, idempotency_scope: str,
          idempotency_key: str, reference_type: str = "", reference_id: str = "",
          description: str = "", metadata: dict | None = None, req_hash: str = "") -> Posted:
    """Take coins from the wallet following the admin spending order; `destination` is the
    system account that receives them (a game pool, for example)."""

    def build(wallets):
        split = ledger.split_for_spending(wallets[str(user.pk)], amount)
        legs = [Leg(ledger.user_account(user.pk, cat), DEBIT, n) for cat, n in split.items()]
        legs.append(Leg(destination, CREDIT, amount))
        return legs

    return ledger.apply(
        kind=kind, legs=build, lock_users=[user.pk], user=user,
        idempotency_scope=idempotency_scope, idempotency_key=idempotency_key,
        reference_type=reference_type, reference_id=reference_id, description=description,
        metadata=metadata, req_hash=req_hash,
    )


def reverse(original: JournalTransaction, *, idempotency_scope: str, idempotency_key: str,
            kind: str, description: str = "", reference_type: str = "",
            reference_id: str = "") -> Posted:
    """Undo `original` with compensating entries on the same accounts (opposite directions)."""
    if JournalTransaction.objects.filter(reverses=original).exists():
        existing = ledger._find(idempotency_scope, idempotency_key)
        if existing and existing.reverses_id == original.pk:
            return ledger._replay(existing, "")
        raise AlreadyReversed()

    entries = list(LedgerEntry.objects.filter(transaction=original).select_related("account"))
    user_ids = {e.account.user_id for e in entries if e.account.user_id}

    def build(_wallets):
        return [
            Leg(e.account, CREDIT if e.direction == DEBIT else DEBIT, e.amount) for e in entries
        ]

    try:
        return ledger.apply(
            kind=kind, legs=build, lock_users=user_ids, user=original.user_id,
            idempotency_scope=idempotency_scope, idempotency_key=idempotency_key,
            reference_type=reference_type, reference_id=reference_id,
            description=description or f"Reversal of {original.pk}", reverses=original,
            metadata={"reverses": str(original.pk)},
        )
    except IntegrityError as exc:  # unique reverses_id: someone reversed it concurrently
        raise AlreadyReversed() from exc


def transfer(sender, recipient, amount: int, *, idempotency_key: str, note: str = "") -> Transfer:
    """Move coins between two users. The recipient receives the same categories the
    sender's coins came from, so every coin keeps its origin."""
    settings_ = TransferSettings.load()
    req_hash = ledger.request_hash(
        {"to": str(recipient.pk), "amount": amount, "note": note})

    existing = Transfer.objects.filter(sender=sender, idempotency_key=idempotency_key).first()
    if existing:
        if existing.journal_transaction.request_hash != req_hash:
            raise IdempotencyConflict()
        return existing

    if not settings_.enabled:
        raise TransferError("Transfers are currently disabled.", code="transfers_disabled")
    if sender.pk == recipient.pk:
        raise TransferError("You cannot transfer coins to yourself.", code="self_transfer")
    if not recipient.is_active:
        raise TransferError("The recipient cannot receive coins.", code="recipient_unavailable")
    if amount < settings_.min_amount:
        raise TransferError(f"The minimum transfer is {settings_.min_amount} coins.",
                            code="transfer_below_minimum",
                            details={"minimum": settings_.min_amount})
    if settings_.max_amount is not None and amount > settings_.max_amount:
        raise TransferError(f"The maximum transfer is {settings_.max_amount} coins.",
                            code="transfer_limit_exceeded",
                            details={"maximum": settings_.max_amount})

    def build(wallets):
        _check_daily_limits(sender, amount, settings_)
        split = ledger.split_for_spending(wallets[str(sender.pk)], amount)
        legs = []
        for cat, n in split.items():
            legs.append(Leg(ledger.user_account(sender.pk, cat), DEBIT, n))
            legs.append(Leg(ledger.user_account(recipient.pk, cat), CREDIT, n))
        return legs

    with transaction.atomic():
        posted = ledger.apply(
            kind="transfer", legs=build, lock_users=[sender.pk, recipient.pk], user=sender,
            idempotency_scope=f"transfer:{sender.pk}", idempotency_key=idempotency_key,
            reference_type="transfer", description=note or "Coin transfer", req_hash=req_hash,
            metadata={"recipient": str(recipient.pk)},
        )
        result, _ = Transfer.objects.get_or_create(
            journal_transaction=posted.transaction,
            defaults={
                "sender": sender, "recipient": recipient, "amount": amount,
                "breakdown": {c: -v for c, v in posted.breakdown.items()},
                "idempotency_key": idempotency_key, "note": note,
            },
        )
        return result


def _check_daily_limits(sender, amount: int, cfg: TransferSettings) -> None:
    if cfg.daily_limit is None and cfg.daily_count_limit is None:
        return
    start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    totals = Transfer.objects.filter(sender=sender, created_at__gte=start).aggregate(
        total=Sum("amount"), n=Count("id"))
    if cfg.daily_limit is not None and (totals["total"] or 0) + amount > cfg.daily_limit:
        raise TransferError("Daily transfer limit reached.", code="transfer_limit_exceeded",
                            details={"daily_limit": cfg.daily_limit})
    if cfg.daily_count_limit is not None and (totals["n"] or 0) >= cfg.daily_count_limit:
        raise TransferError("Daily transfer count reached.", code="transfer_limit_exceeded",
                            details={"daily_count_limit": cfg.daily_count_limit})



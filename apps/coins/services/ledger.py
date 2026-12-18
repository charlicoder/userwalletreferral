"""Double-entry posting and wallet balance updates. Everything that moves coins goes
through `apply()`, so locking, idempotency and balance checks live in exactly one place."""

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from apps.core.correlation import get_correlation_id

from ..models import (
    Category,
    JournalTransaction,
    LedgerAccount,
    LedgerEntry,
    SpendingPolicy,
    Wallet,
)
from .errors import IdempotencyConflict, InsufficientBalance, WalletFrozen, WalletNotFound

DEBIT = LedgerEntry.Direction.DEBIT
CREDIT = LedgerEntry.Direction.CREDIT
CATEGORIES = [c.value for c in Category]


@dataclass
class Leg:
    account: LedgerAccount
    direction: str
    amount: int
    balance_after: int | None = None


@dataclass
class Posted:
    """Result of apply(); `created` is False when an idempotent retry returned the original."""

    transaction: JournalTransaction
    created: bool
    breakdown: dict[str, int] = field(default_factory=dict)  # signed change per category
    balance_before: int | None = None
    balance_after: int | None = None
    balances: dict[str, int] = field(default_factory=dict)


def request_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def user_account(user_id, category: str) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(
        code=f"user:{user_id}:{category}",
        defaults={"kind": LedgerAccount.Kind.USER, "user_id": user_id, "category": category},
    )
    return account


def system_account(code: str) -> LedgerAccount:
    account, _ = LedgerAccount.objects.get_or_create(
        code=code, defaults={"kind": LedgerAccount.Kind.SYSTEM}
    )
    return account


def spending_order() -> list[str]:
    return list(SpendingPolicy.load().order)


def _find(scope: str, key: str) -> JournalTransaction | None:
    return JournalTransaction.objects.filter(
        idempotency_scope=scope, idempotency_key=key
    ).first()


def _replay(tx: JournalTransaction, req_hash: str) -> Posted:
    if req_hash and tx.request_hash and tx.request_hash != req_hash:
        raise IdempotencyConflict()
    summary = tx.metadata.get("summary", {})
    return Posted(
        tx, False,
        breakdown=summary.get("breakdown", {}),
        balance_before=summary.get("balance_before"),
        balance_after=summary.get("balance_after"),
        balances=summary.get("balances", {}),
    )


def apply(
    *,
    kind: str,
    legs: Iterable[Leg] | Callable[[dict], Iterable[Leg]],
    idempotency_scope: str,
    idempotency_key: str,
    lock_users: Iterable = (),
    user=None,
    reference_type: str = "",
    reference_id: str = "",
    description: str = "",
    metadata: dict | None = None,
    reverses: JournalTransaction | None = None,
    req_hash: str = "",
) -> Posted:
    """Post one balanced journal transaction and update the cached wallet balances.

    `legs` may be a callable taking the locked wallets (`{user_id: Wallet}`) so callers can
    decide amounts (for example the spending split) from balances they can trust.
    `user` is the primary user, whose balance change is summarised on the result.
    """
    existing = _find(idempotency_scope, idempotency_key)
    if existing:
        return _replay(existing, req_hash)

    lock_ids = sorted({str(u) for u in lock_users})
    with transaction.atomic():
        wallets = {
            str(w.user_id): w
            for w in Wallet.objects.select_for_update()
            .filter(user_id__in=lock_ids).order_by("user_id")
        }
        if len(wallets) != len(lock_ids):
            raise WalletNotFound()
        existing = _find(idempotency_scope, idempotency_key)  # authoritative, under the lock
        if existing:
            return _replay(existing, req_hash)

        leg_list = list(legs(wallets) if callable(legs) else legs)
        _check_balanced(leg_list)

        primary = str(user.pk if hasattr(user, "pk") else user) if user else None
        before = after = None
        change = {c: 0 for c in CATEGORIES}
        if primary in wallets:
            before = wallets[primary].total_balance

        touched: set[str] = set()
        for leg in leg_list:
            uid = str(leg.account.user_id) if leg.account.user_id else None
            if not uid:
                continue
            wallet = wallets[uid]
            attr = f"{leg.account.category}_balance"
            delta = leg.amount if leg.direction == CREDIT else -leg.amount
            if delta < 0 and wallet.status == Wallet.Status.FROZEN:
                raise WalletFrozen()
            new_value = getattr(wallet, attr) + delta
            if new_value < 0:
                raise InsufficientBalance(details={"category": leg.account.category})
            setattr(wallet, attr, new_value)
            leg.balance_after = new_value
            touched.add(uid)
            if uid == primary:
                change[leg.account.category] += delta

        balances = {}
        if primary in wallets:
            w = wallets[primary]
            after = w.total_balance
            balances = {c: getattr(w, f"{c}_balance") for c in CATEGORIES}

        meta = dict(metadata or {})
        meta["summary"] = {
            "breakdown": {c: v for c, v in change.items() if v},
            "balance_before": before,
            "balance_after": after,
            "balances": balances,
        }
        try:
            with transaction.atomic():
                tx = JournalTransaction.objects.create(
                    kind=kind,
                    user_id=primary,
                    reference_type=reference_type,
                    reference_id=str(reference_id),
                    idempotency_scope=idempotency_scope,
                    idempotency_key=idempotency_key,
                    request_hash=req_hash,
                    correlation_id=get_correlation_id(),
                    reverses=reverses,
                    description=description[:255],
                    metadata=meta,
                )
        except IntegrityError:
            existing = _find(idempotency_scope, idempotency_key)
            if existing:
                return _replay(existing, req_hash)
            raise
        LedgerEntry.objects.bulk_create([
            LedgerEntry(
                transaction=tx, account=leg.account, direction=leg.direction,
                amount=leg.amount, balance_after=leg.balance_after,
                coin_category=leg.account.category,
            )
            for leg in leg_list
        ])
        for uid in touched:
            wallet = wallets[uid]
            wallet.version += 1
            wallet.save(update_fields=[
                "purchased_balance", "promotional_balance", "winnings_balance",
                "version", "updated_at",
            ])
        return Posted(tx, True, breakdown=meta["summary"]["breakdown"], balance_before=before,
                      balance_after=after, balances=balances)


def _check_balanced(legs: list[Leg]) -> None:
    if len(legs) < 2 or any(leg.amount <= 0 for leg in legs):
        raise ValueError("A journal transaction needs at least two legs with positive amounts.")
    debit = sum(leg.amount for leg in legs if leg.direction == DEBIT)
    credit = sum(leg.amount for leg in legs if leg.direction == CREDIT)
    if debit != credit:
        raise ValueError(f"Unbalanced legs: debits {debit} != credits {credit}.")


def split_for_spending(wallet: Wallet, amount: int) -> dict[str, int]:
    """How `amount` is taken from the wallet's categories, following the admin spending order."""
    remaining = amount
    split: dict[str, int] = {}
    for category in spending_order():
        take = min(getattr(wallet, f"{category}_balance"), remaining)
        if take:
            split[category] = take
            remaining -= take
        if not remaining:
            break
    if remaining:
        raise InsufficientBalance(details={"available": wallet.total_balance, "needed": amount})
    return split

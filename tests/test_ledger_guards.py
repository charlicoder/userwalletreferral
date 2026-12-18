"""The ledger is protected by the database itself, not only by application code."""

import pytest
from django.db import IntegrityError, connection, transaction

from apps.coins.models import JournalTransaction, LedgerAccount, LedgerEntry, Wallet
from apps.users.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture
def accounts():
    user = User.objects.create_user(email="a@example.com", password="x")
    return (
        LedgerAccount.objects.create(code="system:promo:welcome", kind="system"),
        LedgerAccount.objects.create(code=f"user:{user.id}:promotional", kind="user", user=user,
                                     category="promotional"),
    )


def journal(key="k1"):
    return JournalTransaction.objects.create(kind="welcome_bonus", idempotency_scope="t",
                                             idempotency_key=key)


def entry(tx, account, direction, amount):
    return LedgerEntry.objects.create(transaction=tx, account=account, direction=direction,
                                      amount=amount)


def test_balanced_transaction_commits(accounts):
    system, user_acct = accounts
    tx = journal()
    entry(tx, system, "debit", 300)
    entry(tx, user_acct, "credit", 300)
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # what COMMIT does


def test_unbalanced_transaction_is_rejected(accounts):
    system, user_acct = accounts
    tx = journal()
    entry(tx, system, "debit", 300)
    entry(tx, user_acct, "credit", 299)
    with pytest.raises(IntegrityError, match="unbalanced"), connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_single_sided_transaction_is_rejected(accounts):
    system, _ = accounts
    entry(journal(), system, "debit", 5)
    with pytest.raises(IntegrityError, match="unbalanced"), connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_ledger_rows_cannot_be_updated_or_deleted(accounts):
    system, user_acct = accounts
    tx = journal()
    e1 = entry(tx, system, "debit", 10)
    entry(tx, user_acct, "credit", 10)
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        LedgerEntry.objects.filter(pk=e1.pk).update(amount=11)
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        LedgerEntry.objects.filter(pk=e1.pk).delete()
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        JournalTransaction.objects.filter(pk=tx.pk).update(description="edited")


def test_amount_must_be_positive(accounts):
    system, _ = accounts
    with pytest.raises(IntegrityError), transaction.atomic():
        entry(journal(), system, "debit", 0)


def test_duplicate_idempotency_key_is_rejected():
    journal("same")
    with pytest.raises(IntegrityError), transaction.atomic():
        journal("same")


def test_wallet_balance_cannot_go_negative():
    user = User.objects.create_user(email="b@example.com", password="x")
    with pytest.raises(IntegrityError), transaction.atomic():
        Wallet.objects.create(user=user, winnings_balance=-1)

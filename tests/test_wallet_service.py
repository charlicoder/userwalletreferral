import threading

import pytest
from django.db import connection

from apps.coins.models import JournalTransaction, SpendingPolicy, TransferSettings, Wallet
from apps.coins.services import ledger, wallet
from apps.coins.services.errors import (
    AlreadyReversed,
    IdempotencyConflict,
    InsufficientBalance,
    TransferError,
    WalletFrozen,
)
from apps.coins.services.reconcile import check_wallet

from .factories import make_user

pytestmark = pytest.mark.django_db


def pool(name="ludo"):
    return ledger.system_account(f"system:game:{name}")


def fund(user, *, purchased=0, promotional=0, winnings=0):
    for category, amount in (("purchased", purchased), ("promotional", promotional),
                             ("winnings", winnings)):
        if amount:
            wallet.credit(user, category, amount, source="system:test", kind="admin_credit",
                          idempotency_scope="test", idempotency_key=f"{user.pk}-{category}")
    return Wallet.objects.get(user=user)


def balances(user):
    w = Wallet.objects.get(user=user)
    return (w.purchased_balance, w.promotional_balance, w.winnings_balance)


def settle():
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # run the "ledger must balance" check


def test_new_wallet_gets_the_welcome_bonus():
    user = make_user()
    assert balances(user) == (0, 300, 0)
    assert wallet.create_wallet(user).total_balance == 300  # second call changes nothing
    assert JournalTransaction.objects.filter(kind="welcome_bonus").count() == 1
    settle()


def test_welcome_bonus_is_set_in_the_admin_settings():
    policy = SpendingPolicy.load()
    policy.welcome_bonus = 50
    policy.save()
    assert balances(make_user()) == (0, 50, 0)


def test_spending_follows_the_configured_order():
    user = make_user()
    fund(user, purchased=1000, winnings=50)
    result = wallet.spend(user, 400, destination=pool(), kind="game_debit",
                          idempotency_scope="game:ludo", idempotency_key="m1")
    assert result.breakdown == {"promotional": -300, "winnings": -50, "purchased": -50}
    assert balances(user) == (950, 0, 0)
    assert (result.balance_before, result.balance_after) == (1350, 950)
    settle()
    assert check_wallet(Wallet.objects.get(user=user)) == {}


def test_spending_order_can_be_changed_in_the_admin():
    user = make_user()
    fund(user, purchased=1000)
    policy = SpendingPolicy.load()
    policy.order = ["purchased", "winnings", "promotional"]
    policy.save()
    wallet.spend(user, 100, destination=pool(), kind="game_debit",
                 idempotency_scope="g", idempotency_key="k")
    assert balances(user) == (900, 300, 0)


def test_cannot_spend_more_than_the_total():
    user = make_user()
    with pytest.raises(InsufficientBalance):
        wallet.spend(user, 301, destination=pool(), kind="game_debit",
                     idempotency_scope="g", idempotency_key="k")
    assert balances(user) == (0, 300, 0)


def test_retry_with_same_key_does_not_debit_twice():
    user = make_user()
    first = wallet.spend(user, 100, destination=pool(), kind="game_debit",
                         idempotency_scope="g", idempotency_key="k", req_hash="h1")
    again = wallet.spend(user, 100, destination=pool(), kind="game_debit",
                         idempotency_scope="g", idempotency_key="k", req_hash="h1")
    assert first.created and not again.created
    assert again.transaction.pk == first.transaction.pk
    assert again.balance_after == first.balance_after == 200
    assert balances(user) == (0, 200, 0)


def test_same_key_with_a_different_request_is_rejected():
    user = make_user()
    wallet.spend(user, 100, destination=pool(), kind="game_debit",
                 idempotency_scope="g", idempotency_key="k", req_hash="h1")
    with pytest.raises(IdempotencyConflict):
        wallet.spend(user, 150, destination=pool(), kind="game_debit",
                     idempotency_scope="g", idempotency_key="k", req_hash="h2")


def test_frozen_wallet_cannot_spend_but_can_receive():
    user = make_user()
    Wallet.objects.filter(user=user).update(status="frozen")
    with pytest.raises(WalletFrozen):
        wallet.spend(user, 10, destination=pool(), kind="game_debit",
                     idempotency_scope="g", idempotency_key="k")
    wallet.credit(user, "winnings", 5, source=pool(), kind="game_credit",
                  idempotency_scope="g", idempotency_key="win")
    assert balances(user) == (0, 300, 5)


def test_reversal_restores_the_original_categories_once():
    user = make_user()
    fund(user, winnings=50)
    spent = wallet.spend(user, 320, destination=pool(), kind="game_debit",
                         idempotency_scope="g", idempotency_key="k")
    assert balances(user) == (0, 0, 30)
    undone = wallet.reverse(spent.transaction, idempotency_scope="g", idempotency_key="r",
                            kind="game_reversal")
    assert balances(user) == (0, 300, 50)
    assert undone.transaction.reverses_id == spent.transaction.pk
    with pytest.raises(AlreadyReversed):
        wallet.reverse(spent.transaction, idempotency_scope="g", idempotency_key="r2",
                       kind="game_reversal")
    again = wallet.reverse(spent.transaction, idempotency_scope="g", idempotency_key="r",
                           kind="game_reversal")
    assert not again.created
    settle()
    assert check_wallet(Wallet.objects.get(user=user)) == {}


def test_reversing_a_win_fails_if_the_coins_were_already_spent():
    user = make_user()
    won = wallet.credit(user, "winnings", 100, source=pool(), kind="game_credit",
                        idempotency_scope="g", idempotency_key="win")
    wallet.spend(user, 380, destination=pool("chess"), kind="game_debit",
                 idempotency_scope="g", idempotency_key="spend")
    with pytest.raises(InsufficientBalance):
        wallet.reverse(won.transaction, idempotency_scope="g", idempotency_key="r",
                       kind="game_reversal")


# ---- transfers --------------------------------------------------------------------------


def test_transfer_keeps_the_origin_of_each_coin():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    fund(alice, purchased=500, winnings=100)
    result = wallet.transfer(alice, bob, 450, idempotency_key="t1", note="gift")
    # spending order takes 300 promo, then 100 winnings, then 50 purchased
    assert result.breakdown == {"promotional": 300, "winnings": 100, "purchased": 50}
    assert balances(alice) == (450, 0, 0)
    assert balances(bob) == (50, 600, 100)
    settle()
    for user in (alice, bob):
        assert check_wallet(Wallet.objects.get(user=user)) == {}


def test_transfer_retry_is_idempotent():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    first = wallet.transfer(alice, bob, 100, idempotency_key="t1")
    again = wallet.transfer(alice, bob, 100, idempotency_key="t1")
    assert first.pk == again.pk
    assert balances(alice) == (0, 200, 0)
    with pytest.raises(IdempotencyConflict):
        wallet.transfer(alice, bob, 120, idempotency_key="t1")


def test_transfer_rules():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    cfg = TransferSettings.load()
    cfg.min_amount, cfg.max_amount = 50, 200
    cfg.save()
    with pytest.raises(TransferError) as below:
        wallet.transfer(alice, bob, 49, idempotency_key="k1")
    assert below.value.error_code == "transfer_below_minimum"
    with pytest.raises(TransferError) as above:
        wallet.transfer(alice, bob, 201, idempotency_key="k2")
    assert above.value.error_code == "transfer_limit_exceeded"
    with pytest.raises(TransferError) as self_:
        wallet.transfer(alice, alice, 60, idempotency_key="k3")
    assert self_.value.error_code == "self_transfer"
    cfg.enabled = False
    cfg.save()
    with pytest.raises(TransferError) as off:
        wallet.transfer(alice, bob, 60, idempotency_key="k4")
    assert off.value.error_code == "transfers_disabled"
    assert balances(alice) == (0, 300, 0)


def test_transfer_daily_limits():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    cfg = TransferSettings.load()
    cfg.daily_limit = 150
    cfg.save()
    wallet.transfer(alice, bob, 100, idempotency_key="k1")
    with pytest.raises(TransferError) as exc:
        wallet.transfer(alice, bob, 60, idempotency_key="k2")
    assert exc.value.error_code == "transfer_limit_exceeded"


def test_cannot_transfer_to_an_inactive_account():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    bob.is_active = False
    bob.save()
    with pytest.raises(TransferError) as exc:
        wallet.transfer(alice, bob, 20, idempotency_key="k")
    assert exc.value.error_code == "recipient_unavailable"


# ---- concurrency -------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_parallel_spends_never_overdraw_and_stay_balanced():
    user = make_user()
    results, errors = [], []

    def worker(i):
        try:
            wallet.spend(user, 40, destination=pool(), kind="game_debit",
                         idempotency_scope="g", idempotency_key=f"k{i}")
            results.append(i)
        except InsufficientBalance:
            errors.append(i)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 7 and len(errors) == 5  # 300 coins / 40 = 7 spends
    assert balances(user) == (0, 20, 0)
    assert check_wallet(Wallet.objects.get(user=user)) == {}


@pytest.mark.django_db(transaction=True)
def test_parallel_duplicate_requests_are_applied_once():
    user = make_user()
    outcomes = []

    def worker():
        try:
            outcomes.append(wallet.spend(user, 100, destination=pool(), kind="game_debit",
                                         idempotency_scope="g", idempotency_key="same",
                                         req_hash="h").created)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == [False] * 7 + [True]
    assert balances(user) == (0, 200, 0)


@pytest.mark.django_db(transaction=True)
def test_opposite_transfers_do_not_deadlock():
    alice, bob = make_user("a@example.com"), make_user("b@example.com")
    fund(alice, purchased=1000)
    fund(bob, purchased=1000)
    failures = []

    def worker(src, dst, n):
        try:
            for i in range(10):
                wallet.transfer(src, dst, 10, idempotency_key=f"{n}-{i}")
        except Exception as exc:  # noqa: BLE001
            failures.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(alice, bob, "ab")),
               threading.Thread(target=worker, args=(bob, alice, "ba"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failures == []
    total = sum(sum(balances(u)) for u in (alice, bob))
    assert total == 2 * 1300

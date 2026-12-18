import pytest
from django.urls import reverse

from apps.coins.models import CoinPackage, TransferSettings, Wallet
from apps.coins.services import ledger, wallet

pytestmark = pytest.mark.django_db


def idem(key="transfer-0001"):
    return {"HTTP_IDEMPOTENCY_KEY": key}


def test_wallet_shows_the_three_balances(auth_client):
    client, user = auth_client()
    wallet.credit(user, "winnings", 40, source="system:game:ludo", kind="game_credit",
                  idempotency_scope="g", idempotency_key="w1")
    data = client.get(reverse("coins:wallet")).data
    assert data == {"purchased": 0, "promotional": 300, "winnings": 40, "total": 340,
                    "status": "active"}


def test_transaction_history_lists_ledger_lines_newest_first(auth_client):
    client, user = auth_client()
    wallet.spend(user, 50, destination=ledger.system_account("system:game:ludo"),
                 kind="game_debit", idempotency_scope="g", idempotency_key="s1",
                 description="Ludo entry")
    rows = client.get(reverse("coins:transactions")).data["results"]
    assert [(r["kind"], r["type"], r["amount"], r["balance_after"]) for r in rows] == [
        ("game_debit", "debit", 50, 250), ("welcome_bonus", "credit", 300, 300)]
    only = client.get(reverse("coins:transactions"), {"kind": "welcome_bonus"}).data["results"]
    assert len(only) == 1 and only[0]["category"] == "promotional"


def test_users_only_see_their_own_history(auth_client):
    client, _ = auth_client()
    _, other = auth_client("other@example.com")
    wallet.credit(other, "purchased", 99, source="system:test", kind="admin_credit",
                  idempotency_scope="t", idempotency_key="x")
    assert len(client.get(reverse("coins:transactions")).data["results"]) == 1


def test_packages_follow_the_admin_configuration_and_country(auth_client):
    client, user = auth_client()
    user.profile.country = "BD"
    user.profile.save()
    CoinPackage.objects.create(name="A", price_amount=10, purchased_coins=1000, bonus_coins=100)
    CoinPackage.objects.create(name="BD only", price_amount=5, purchased_coins=500,
                               countries=["BD"])
    CoinPackage.objects.create(name="US only", price_amount=5, purchased_coins=500,
                               countries=["US"])
    CoinPackage.objects.create(name="Off", price_amount=5, purchased_coins=1, is_active=False)
    names = [p["name"] for p in client.get(reverse("coins:packages")).data]
    assert sorted(names) == ["A", "BD only"]
    first = next(p for p in client.get(reverse("coins:packages")).data if p["name"] == "A")
    assert first["total_coins"] == 1100


def test_transfer_between_users(auth_client):
    sender, sender_user = auth_client("a@example.com")
    _, receiver = auth_client("b@example.com")
    response = sender.post(reverse("coins:transfer"),
                           {"recipient": "b@example.com", "amount": 120, "note": "hi"},
                           format="json", **idem())
    assert response.status_code == 201, response.data
    assert response.data["direction"] == "sent" and response.data["breakdown"] == {
        "promotional": 120}
    assert Wallet.objects.get(user=receiver).promotional_balance == 420
    assert Wallet.objects.get(user=sender_user).promotional_balance == 180
    same = sender.post(reverse("coins:transfer"), {"recipient": "b@example.com", "amount": 120,
                                                   "note": "hi"}, format="json", **idem())
    assert same.status_code == 201 and same.data["id"] == response.data["id"]
    assert Wallet.objects.get(user=sender_user).promotional_balance == 180
    listing = sender.get(reverse("coins:transfers")).data["results"]
    assert [t["direction"] for t in listing] == ["sent"]


def test_transfer_recipient_can_be_found_by_id_mobile_or_referral_code(auth_client):
    sender, _ = auth_client("a@example.com")
    _, bob = auth_client("b@example.com")
    from apps.referrals.services import ensure_code

    for i, who in enumerate((str(bob.pk), ensure_code(bob).code.lower())):
        r = sender.post(reverse("coins:transfer"), {"recipient": who, "amount": 20},
                        format="json", **idem(f"transfer-id-{i}"))
        assert r.status_code == 201, r.data


def test_transfer_validation_errors(auth_client):
    sender, _ = auth_client("a@example.com")
    auth_client("b@example.com")
    url = reverse("coins:transfer")
    assert sender.post(url, {"recipient": "b@example.com", "amount": 20},
                       format="json").status_code == 400  # no Idempotency-Key
    cfg = TransferSettings.load()
    cfg.min_amount = 50
    cfg.save()
    low = sender.post(url, {"recipient": "b@example.com", "amount": 20}, format="json", **idem())
    assert low.status_code == 400 and low.data["error"]["code"] == "transfer_below_minimum"
    assert low.data["error"]["details"] == {"minimum": 50}
    many = sender.post(url, {"recipient": "b@example.com", "amount": 5000}, format="json",
                       **idem("transfer-0002"))
    assert many.data["error"]["code"] == "insufficient_balance"
    ghost = sender.post(url, {"recipient": "nobody@example.com", "amount": 60}, format="json",
                        **idem("transfer-0003"))
    assert ghost.data["error"]["code"] == "recipient_not_found"
    mine = sender.post(url, {"recipient": "a@example.com", "amount": 60}, format="json",
                       **idem("transfer-0004"))
    assert mine.data["error"]["code"] == "self_transfer"

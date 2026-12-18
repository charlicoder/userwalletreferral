import json
import time
import uuid
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.coins.game_auth import sign
from apps.coins.models import Game, GameCredential, GameTransaction, Wallet
from apps.coins.services import games as game_keys
from apps.coins.services.reconcile import check_wallet

from .factories import make_user

pytestmark = pytest.mark.django_db


class GameClient:
    """Signs requests the way a game server must."""

    def __init__(self, game, key_id, secret):
        self.game, self.key_id, self.secret = game, key_id, secret
        self.http = APIClient()

    def call(self, method, name, payload=None, *, query="", ts=None, nonce=None, secret=None,
             key_id=None, tamper=False):
        path = reverse(f"coins:{name}") + (f"?{query}" if query else "")
        body = json.dumps(payload).encode() if payload is not None else b""
        ts = str(ts if ts is not None else int(time.time()))
        nonce = nonce or uuid.uuid4().hex
        signature = sign(secret or self.secret, method=method, path=path, timestamp=ts,
                         nonce=nonce, body=body)
        headers = {"HTTP_X_GAME_KEY": key_id or self.key_id, "HTTP_X_GAME_TIMESTAMP": ts,
                   "HTTP_X_GAME_NONCE": nonce, "HTTP_X_GAME_SIGNATURE": signature}
        if tamper:
            body = body.replace(b"100", b"999")
        return self.http.generic(method, path, body, content_type="application/json", **headers)

    def post(self, name, payload, **kw):
        return self.call("POST", name, payload, **kw)

    def get(self, name, query="", **kw):
        return self.call("GET", name, None, query=query, **kw)


def make_game(slug="ludo", permissions=("balance", "deduct", "credit", "reverse")):
    game = Game.objects.create(slug=slug, name=slug.title(), permissions=list(permissions))
    credential, secret = game_keys.issue_key(game)
    return GameClient(game, credential.key_id, secret)


@pytest.fixture
def ludo():
    return make_game()


@pytest.fixture
def player():
    return make_user("player@example.com")


def wallet_of(user):
    return Wallet.objects.get(user=user)


def deduct(game, player, amount=100, ref="match-1", **extra):
    return game.post("game-deduct", {"user_id": str(player.pk), "amount": amount,
                                     "game_reference": ref, **extra})


# ---- authentication ---------------------------------------------------------------------


def test_a_new_game_gets_its_own_pool_account(ludo):
    assert ludo.game.pool_account.code == "system:game:ludo"


def test_balance_with_a_valid_signature(ludo, player):
    response = ludo.get("game-balance", f"user_id={player.pk}")
    assert response.status_code == 200, response.content
    assert response.json() == {"user_id": str(player.pk), "purchased": 0, "promotional": 300,
                               "winnings": 0, "total": 300, "wallet_status": "active"}


@pytest.mark.parametrize("case", ["wrong_secret", "tampered_body", "unknown_key", "stale",
                                  "future", "no_headers"])
def test_bad_signatures_are_rejected(ludo, player, case):
    args = {"wrong_secret": {"secret": "x" * 20}, "tampered_body": {"tamper": True},
            "unknown_key": {"key_id": "gk_nope"},
            "stale": {"ts": int(time.time()) - 3600}, "future": {"ts": int(time.time()) + 3600}}
    if case == "no_headers":
        response = APIClient().post(reverse("coins:game-deduct"), {}, format="json")
    else:
        response = deduct(ludo, player, amount=100, **{}) if False else ludo.post(
            "game-deduct", {"user_id": str(player.pk), "amount": 100, "game_reference": "r"},
            **args[case])
    assert response.status_code == 401
    assert wallet_of(player).total_balance == 300


def test_a_replayed_request_is_rejected(ludo, player):
    first = ludo.post("game-deduct", {"user_id": str(player.pk), "amount": 10,
                                      "game_reference": "r1"}, nonce="nonce-1")
    again = ludo.post("game-deduct", {"user_id": str(player.pk), "amount": 10,
                                      "game_reference": "r1"}, nonce="nonce-1")
    assert first.status_code == 201
    assert again.status_code == 401 and again.json()["error"]["code"] == "replay_detected"
    assert wallet_of(player).total_balance == 290


def test_revoked_expired_and_suspended_keys_stop_working(ludo, player):
    GameCredential.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    expired = ludo.get("game-balance", f"user_id={player.pk}")
    assert expired.status_code == 401 and expired.json()["error"]["code"] == "key_revoked"
    GameCredential.objects.update(expires_at=None, status="revoked")
    assert ludo.get("game-balance", f"user_id={player.pk}").status_code == 401
    GameCredential.objects.update(status="active")
    Game.objects.update(status="suspended")
    assert ludo.get("game-balance", f"user_id={player.pk}").status_code == 403


def test_rotation_keeps_the_old_key_for_a_grace_period(ludo, player):
    credential, secret = game_keys.rotate(ludo.game, grace_hours=1)
    fresh = GameClient(ludo.game, credential.key_id, secret)
    assert fresh.get("game-balance", f"user_id={player.pk}").status_code == 200
    assert ludo.get("game-balance", f"user_id={player.pk}").status_code == 200
    GameCredential.objects.filter(key_id=ludo.key_id).update(
        expires_at=timezone.now() - timedelta(seconds=1))
    assert ludo.get("game-balance", f"user_id={player.pk}").status_code == 401


def test_secrets_are_encrypted_at_rest(ludo):
    stored = GameCredential.objects.get(key_id=ludo.key_id).secret_encrypted
    assert ludo.secret not in stored and game_keys.decrypt_secret(stored) == ludo.secret


def test_a_game_only_gets_the_permissions_it_was_given(player):
    watcher = make_game("watch", permissions=("balance",))
    assert watcher.get("game-balance", f"user_id={player.pk}").status_code == 200
    denied = deduct(watcher, player)
    assert denied.status_code == 403
    assert wallet_of(player).total_balance == 300


def test_player_tokens_and_game_keys_are_not_interchangeable(ludo, auth_client):
    client, user = auth_client("p2@example.com")
    assert client.get(reverse("coins:game-balance"), {"user_id": str(user.pk)}).status_code == 401
    assert ludo.http.get(reverse("coins:wallet")).status_code == 401


# ---- deduct ---------------------------------------------------------------------------------


def test_deduct_follows_the_spending_order_and_records_the_transaction(ludo, player):
    response = deduct(ludo, player, 120, "match-1", reason="entry fee")
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["type"] == "deduct" and body["amount"] == 120
    assert body["breakdown"] == {"promotional": 120}
    assert (body["balance_before"], body["balance_after"]) == (300, 180)
    assert body["status"] == "completed" and body["correlation_id"]
    assert wallet_of(player).promotional_balance == 180
    assert GameTransaction.objects.count() == 1


def test_the_same_reference_never_deducts_twice(ludo, player):
    first = deduct(ludo, player, 100, "m1")
    again = deduct(ludo, player, 100, "m1")
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["transaction_id"] == first.json()["transaction_id"]
    assert wallet_of(player).total_balance == 200
    conflict = deduct(ludo, player, 150, "m1")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_deduct_errors(ludo, player):
    broke = deduct(ludo, player, 301, "m2")
    assert broke.status_code == 400 and broke.json()["error"]["code"] == "insufficient_balance"
    assert broke.json()["error"]["details"] == {"available": 300, "needed": 301}
    ghost = ludo.post("game-deduct", {"user_id": str(uuid.uuid4()), "amount": 5,
                                      "game_reference": "m3"})
    assert ghost.status_code == 404 and ghost.json()["error"]["code"] == "user_not_found"
    assert deduct(ludo, player, 0, "m4").status_code == 400
    Wallet.objects.filter(user=player).update(status="frozen")
    frozen = deduct(ludo, player, 5, "m5")
    assert frozen.status_code == 403 and frozen.json()["error"]["code"] == "wallet_frozen"
    player.is_active = False
    player.save()
    assert deduct(ludo, player, 5, "m6").status_code == 404
    assert wallet_of(player).total_balance == 300


def test_two_games_have_separate_reference_spaces(ludo, player):
    chess = make_game("chess")
    assert deduct(ludo, player, 10, "same-ref").status_code == 201
    assert deduct(chess, player, 10, "same-ref").status_code == 201
    assert wallet_of(player).total_balance == 280


# ---- credit ---------------------------------------------------------------------------------


def test_credit_pays_winnings_once(ludo, player):
    payload = {"user_id": str(player.pk), "amount": 500, "game_reference": "win-1"}
    first = ludo.post("game-credit", payload)
    again = ludo.post("game-credit", payload)
    assert (first.status_code, again.status_code) == (201, 200)
    assert wallet_of(player).winnings_balance == 500
    assert first.json()["breakdown"] == {"winnings": 500}
    assert ludo.post("game-credit", {**payload, "amount": 501}).status_code == 409


def test_promotional_credits_need_their_own_permission(ludo, player):
    payload = {"user_id": str(player.pk), "amount": 50, "game_reference": "promo-1",
               "category": "promotional"}
    assert ludo.post("game-credit", payload).status_code == 403
    allowed = make_game("event", permissions=("credit", "promo_credit"))
    ok = allowed.post("game-credit", payload)
    assert ok.status_code == 201 and wallet_of(player).promotional_balance == 350


# ---- reverse --------------------------------------------------------------------------------


def test_reversing_a_deduct_gives_the_coins_back_once(ludo, player):
    ludo.post("game-credit", {"user_id": str(player.pk), "amount": 50, "game_reference": "w0"})
    deduct(ludo, player, 340, "m1")
    assert (wallet_of(player).promotional_balance, wallet_of(player).winnings_balance) == (0, 10)
    payload = {"original_type": "deduct", "original_game_reference": "m1", "reason": "cancelled"}
    first = ludo.post("game-reverse", payload)
    assert first.status_code == 201, first.content
    assert first.json()["type"] == "reverse" and first.json()["amount"] == 340
    assert (wallet_of(player).promotional_balance, wallet_of(player).winnings_balance) == (300, 50)
    again = ludo.post("game-reverse", payload)
    assert again.status_code == 200
    assert again.json()["transaction_id"] == first.json()["transaction_id"]
    assert GameTransaction.objects.get(game_reference="m1").status == "reversed"
    assert check_wallet(wallet_of(player)) == {}


def test_reverse_errors(ludo, player):
    missing = ludo.post("game-reverse", {"original_type": "deduct",
                                         "original_game_reference": "nope"})
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "original_not_found"
    deduct(ludo, player, 10, "m1")
    other = make_game("chess")
    cross = other.post("game-reverse", {"original_type": "deduct",
                                        "original_game_reference": "m1"})
    assert cross.status_code == 404  # a game can only reverse its own transactions
    ludo.post("game-credit", {"user_id": str(player.pk), "amount": 100, "game_reference": "w1"})
    deduct(ludo, player, 390, "spend-it")  # promo 290 + winnings 100
    spent = ludo.post("game-reverse", {"original_type": "credit",
                                       "original_game_reference": "w1"})
    assert spent.status_code == 400 and spent.json()["error"]["code"] == "insufficient_balance"


# ---- listing ----------------------------------------------------------------------------------


def test_a_game_only_sees_its_own_transactions(ludo, player):
    chess = make_game("chess")
    deduct(ludo, player, 10, "a")
    deduct(chess, player, 20, "b")
    mine = ludo.get("game-transactions").json()["results"]
    assert [t["game_reference"] for t in mine] == ["a"]
    assert ludo.get("game-transactions", "game_reference=zzz").json()["results"] == []
    assert ludo.get("game-transactions", f"user_id={player.pk}&type=deduct"
                    ).json()["results"][0]["amount"] == 10


def test_players_can_list_active_games(auth_client, ludo):
    make_game("old")
    Game.objects.filter(slug="old").update(status="suspended")
    client, _ = auth_client("p3@example.com")
    assert [g["slug"] for g in client.get(reverse("coins:games")).json()] == ["ludo"]

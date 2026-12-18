import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.coins import tasks
from apps.coins.models import CoinPackage, JournalTransaction, Payment, PaymentWebhookEvent, Wallet
from apps.coins.payments import stripe_gateway
from apps.coins.payments.base import GatewayResult, InvalidWebhook
from apps.coins.payments.bkash_gateway import BkashGateway
from apps.coins.services import payments as payment_service
from apps.coins.services.reconcile import check_wallet
from apps.referrals.models import Referral, ReferralReward, ReferralSettings
from apps.referrals.services import ensure_code, pay_purchase_commission, track_registration

from .fake_gateway import FakeGateway

pytestmark = pytest.mark.django_db
GATEWAYS = {"fake": "tests.fake_gateway.FakeGateway",
            "stripe": "apps.coins.payments.stripe_gateway.StripeGateway",
            "bkash": "apps.coins.payments.bkash_gateway.BkashGateway"}


@pytest.fixture(autouse=True)
def _gateways(settings, monkeypatch):
    settings.PAYMENT_GATEWAYS = GATEWAYS
    FakeGateway.answer = GatewayResult("pending")
    # tests run inside a transaction that never commits, so run on_commit hooks right away
    monkeypatch.setattr(payment_service.transaction, "on_commit", lambda fn: fn())


@pytest.fixture
def package():
    return CoinPackage.objects.create(name="A", price_amount=Decimal("10.00"), currency="USD",
                                      purchased_coins=1000, bonus_coins=100)


def balances(user):
    w = Wallet.objects.get(user=user)
    return (w.purchased_balance, w.promotional_balance, w.winnings_balance)


def buy(client, package, gateway="fake"):
    response = client.post(reverse("coins:purchase"),
                           {"package_id": str(package.pk), "gateway": gateway}, format="json")
    assert response.status_code == 201, response.data
    return response.data


def paid(payment_id, amount="10.00", currency="USD"):
    return GatewayResult("succeeded", Decimal(amount), currency)


def webhook(client, payload, signature="ok"):
    return client.post(reverse("coins:payment-webhook", args=["fake"]),
                       data=json.dumps(payload), content_type="application/json",
                       HTTP_X_FAKE_SIGNATURE=signature)


# ---- purchase ---------------------------------------------------------------------------


def test_starting_a_purchase_credits_nothing(auth_client, package):
    client, user = auth_client()
    data = buy(client, package)
    assert data["status"] == "pending" and data["checkout_url"].startswith("https://pay.example/")
    assert (data["purchased_coins"], data["bonus_coins"], data["total_coins"]) == (1000, 100, 1100)
    assert balances(user) == (0, 300, 0)


def test_verified_payment_credits_purchased_and_bonus_coins_once(auth_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    FakeGateway.answer = paid(payment_id)
    first = client.post(reverse("coins:payment-verify"), {"payment_id": payment_id},
                        format="json")
    assert first.status_code == 200 and first.data["status"] == "succeeded"
    assert balances(user) == (1000, 400, 0)
    again = client.post(reverse("coins:payment-verify"), {"payment_id": payment_id},
                        format="json")
    assert again.data["status"] == "succeeded" and balances(user) == (1000, 400, 0)
    payment = Payment.objects.get(pk=payment_id)
    assert payment.journal_transaction.kind == "purchase"
    assert JournalTransaction.objects.filter(kind="purchase").count() == 1
    assert check_wallet(Wallet.objects.get(user=user)) == {}


def test_pending_payment_stays_pending(auth_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    response = client.post(reverse("coins:payment-verify"), {"payment_id": payment_id},
                           format="json")
    assert response.data["status"] == "pending" and balances(user) == (0, 300, 0)


def test_failed_and_cancelled_payments_give_nothing_but_can_still_succeed_later(
        auth_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    for outcome, expected in (("failed", "failed"), ("cancelled", "cancelled")):
        Payment.objects.filter(pk=payment_id).update(status="pending")
        FakeGateway.answer = GatewayResult(outcome)
        client.post(reverse("coins:payment-verify"), {"payment_id": payment_id}, format="json")
        assert Payment.objects.get(pk=payment_id).status == expected
        assert balances(user) == (0, 300, 0)
    FakeGateway.answer = paid(payment_id)
    payment_service.settle(payment_id, FakeGateway.answer)
    assert balances(user) == (1000, 400, 0)


def test_a_payment_with_the_wrong_amount_is_held_for_review(auth_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    payment_service.settle(payment_id, paid(payment_id, amount="1.00"))
    assert Payment.objects.get(pk=payment_id).status == "disputed"
    assert balances(user) == (0, 300, 0)
    payment_service.settle(payment_id, paid(payment_id, currency="EUR"))
    assert balances(user) == (0, 300, 0)


def test_package_without_bonus_posts_a_two_leg_transaction(auth_client):
    client, user = auth_client()
    plain = CoinPackage.objects.create(name="Plain", price_amount=5, currency="USD",
                                       purchased_coins=500)
    payment_id = buy(client, plain)["payment_id"]
    payment_service.settle(payment_id, paid(payment_id, "5.00"))
    assert balances(user) == (500, 300, 0)
    assert Payment.objects.get(pk=payment_id).journal_transaction.entries.count() == 2


def test_purchase_validation(auth_client, package):
    client, user = auth_client()
    user.profile.country = "US"
    user.profile.save()
    package.countries = ["BD"]
    package.save()
    gone = client.post(reverse("coins:purchase"),
                       {"package_id": str(package.pk), "gateway": "fake"}, format="json")
    assert gone.status_code == 404 and gone.data["error"]["code"] == "package_unavailable"
    package.countries = []
    package.save()
    bad = client.post(reverse("coins:purchase"),
                      {"package_id": str(package.pk), "gateway": "paypal"}, format="json")
    assert bad.status_code == 400
    bkash = client.post(reverse("coins:purchase"),
                        {"package_id": str(package.pk), "gateway": "bkash"}, format="json")
    assert bkash.data["error"]["code"] == "gateway_unsupported_currency"


def test_players_cannot_verify_each_others_payments(auth_client, package):
    mine, _ = auth_client("a@example.com")
    theirs, _ = auth_client("b@example.com")
    payment_id = buy(mine, package)["payment_id"]
    response = theirs.post(reverse("coins:payment-verify"), {"payment_id": payment_id},
                           format="json")
    assert response.data["error"]["code"] == "payment_not_found"


# ---- webhooks ---------------------------------------------------------------------------


def test_webhook_credits_once_even_when_delivered_repeatedly(auth_client, api_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    payload = {"event_id": "evt_1", "payment": f"fake_{Payment.objects.get().reference}",
               "status": "succeeded", "amount": "10.00", "currency": "USD"}
    results = [webhook(api_client, payload) for _ in range(3)]
    assert [r.status_code for r in results] == [200, 200, 200]
    assert results[1].json().get("duplicate") and results[2].json().get("duplicate")
    assert balances(user) == (1000, 400, 0)
    # a different event id for the same payment still cannot credit twice
    webhook(api_client, {**payload, "event_id": "evt_2"})
    assert balances(user) == (1000, 400, 0)
    assert PaymentWebhookEvent.objects.count() == 2
    assert Payment.objects.get(pk=payment_id).status == "succeeded"


def test_webhook_with_a_bad_signature_is_rejected(api_client, auth_client, package):
    client, user = auth_client()
    buy(client, package)
    payload = {"event_id": "evt_1", "payment": f"fake_{Payment.objects.get().reference}",
               "status": "succeeded", "amount": "10.00", "currency": "USD"}
    response = webhook(api_client, payload, signature="forged")
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_webhook"
    assert balances(user) == (0, 300, 0) and not PaymentWebhookEvent.objects.exists()


def test_webhooks_for_unknown_payments_and_ignored_events_are_acknowledged(api_client):
    unknown = webhook(api_client, {"event_id": "e", "payment": "nope", "status": "succeeded"})
    ignored = webhook(api_client, {"ignore": True})
    assert (unknown.status_code, ignored.status_code) == (200, 200)


# ---- reconciliation -------------------------------------------------------------------------


def test_reconcile_settles_payments_whose_webhook_never_arrived(auth_client, package):
    client, user = auth_client()
    payment_id = buy(client, package)["payment_id"]
    Payment.objects.filter(pk=payment_id).update(created_at=timezone.now() - timedelta(hours=1))
    FakeGateway.answer = paid(payment_id)
    assert tasks.reconcile_payments()["checked"] == 1
    assert balances(user) == (1000, 400, 0)
    assert tasks.reconcile_wallets()["drift"] == {}


def test_wallet_reconciliation_reports_drift(auth_client):
    _, user = auth_client()
    Wallet.objects.filter(user=user).update(winnings_balance=5)
    result = tasks.reconcile_wallets()
    assert result["drift"][str(user.pk)] == {"winnings": (5, 0)}


# ---- referral commission -----------------------------------------------------------------


@pytest.fixture
def referred(auth_client):
    _, referrer = auth_client("ref@example.com")
    client, buyer = auth_client("buyer@example.com")
    track_registration(buyer, ensure_code(referrer).code, "1.1.1.1", "")
    return client, referrer, buyer


def settle_purchase(client, package, amount="10.00"):
    payment_id = buy(client, package)["payment_id"]
    payment_service.settle(payment_id, paid(payment_id, amount))
    return Payment.objects.get(pk=payment_id)


def test_referrer_earns_ten_percent_of_purchased_coins_as_promotional(referred, package):
    client, referrer, buyer = referred
    settle_purchase(client, package)
    assert balances(buyer) == (1000, 400, 0)
    assert balances(referrer) == (0, 400, 0)  # 300 welcome + 100 commission
    reward = ReferralReward.objects.get(kind="commission")
    assert (reward.amount, reward.basis_amount, reward.percent_applied) == (
        100, 1000, Decimal("10.00"))


def test_commission_is_paid_once_per_purchase(referred, package):
    client, referrer, _ = referred
    payment = settle_purchase(client, package)
    pay_purchase_commission(payment)
    payment_service.settle(payment.pk, paid(payment.pk))
    assert balances(referrer) == (0, 400, 0) and ReferralReward.objects.count() == 1
    settle_purchase(client, package)  # a second purchase earns again
    assert balances(referrer) == (0, 500, 0)


def test_commission_follows_the_admin_settings(referred, package):
    client, referrer, _ = referred
    cfg = ReferralSettings.load()
    cfg.commission_percent = Decimal("2.5")
    cfg.save()
    settle_purchase(client, package)
    assert balances(referrer)[1] == 300 + 25  # 2.5% of 1000

    cfg.commission_basis = "total_coins"
    cfg.commission_percent = Decimal("10")
    cfg.max_commission_per_purchase = 50
    cfg.save()
    settle_purchase(client, package)
    assert balances(referrer)[1] == 300 + 25 + 50  # capped per purchase

    cfg.max_commission_per_purchase = None
    cfg.max_lifetime_commission_per_referral = 100
    cfg.save()
    settle_purchase(client, package)
    assert balances(referrer)[1] == 300 + 25 + 50 + 25  # only 25 left of the 100 lifetime cap
    settle_purchase(client, package)
    assert balances(referrer)[1] == 400


def test_no_commission_below_the_minimum_when_off_or_under_review(referred, package):
    client, referrer, _ = referred
    cfg = ReferralSettings.load()
    cfg.min_qualifying_purchase = 5000
    cfg.save()
    settle_purchase(client, package)
    cfg.min_qualifying_purchase = 0
    cfg.is_active = False
    cfg.save()
    settle_purchase(client, package)
    cfg.is_active = True
    cfg.save()
    Referral.objects.update(review_status="pending")
    settle_purchase(client, package)
    assert balances(referrer) == (0, 300, 0) and not ReferralReward.objects.exists()


def test_users_without_a_referrer_trigger_no_commission(auth_client, package):
    client, _ = auth_client()
    settle_purchase(client, package)
    assert not ReferralReward.objects.exists()


# ---- Stripe ------------------------------------------------------------------------------------


def stripe_signature(secret, body, ts=None):
    ts = int(ts or time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def stripe_event(kind="checkout.session.completed", **session):
    return json.dumps({"id": "evt_123", "object": "event", "type": kind, "data": {"object": {
        "id": "cs_test_1", "object": "checkout.session", "payment_status": "paid",
        "status": "complete", "amount_total": 1000, "currency": "usd", **session}}}).encode()


def test_stripe_webhook_signature_is_verified(settings):
    settings.STRIPE_WEBHOOK_SECRET = "whsec_test"
    gateway = stripe_gateway.StripeGateway()
    body = stripe_event()
    event = gateway.parse_webhook({"Stripe-Signature": stripe_signature("whsec_test", body)}, body)
    assert event.event_id == "evt_123" and event.gateway_payment_id == "cs_test_1"
    assert (event.result.status, event.result.amount, event.result.currency) == (
        "succeeded", Decimal("10"), "USD")
    with pytest.raises(InvalidWebhook):
        gateway.parse_webhook({"Stripe-Signature": stripe_signature("wrong", body)}, body)
    with pytest.raises(InvalidWebhook):
        gateway.parse_webhook({"Stripe-Signature": stripe_signature(
            "whsec_test", body, ts=time.time() - 3600)}, body)
    with pytest.raises(InvalidWebhook):
        gateway.parse_webhook({}, body)


def test_stripe_event_types(settings):
    settings.STRIPE_WEBHOOK_SECRET = "whsec_test"
    gateway = stripe_gateway.StripeGateway()

    def parse(kind, **session):
        body = stripe_event(kind, **session)
        return gateway.parse_webhook({"Stripe-Signature": stripe_signature("whsec_test", body)},
                                     body)

    assert parse("checkout.session.expired", payment_status="unpaid").result.status == "cancelled"
    assert parse("checkout.session.async_payment_failed").result.status == "failed"
    assert parse("customer.created") is None


def test_stripe_purchase_flow_end_to_end(auth_client, package, settings, monkeypatch, api_client):
    settings.STRIPE_WEBHOOK_SECRET = "whsec_test"
    client, user = auth_client()
    created = {}

    class Sessions:
        def create(self, params, options=None):
            created.update(params)
            return type("S", (), {"id": "cs_test_1", "url": "https://checkout.stripe.com/x"})()

    class FakeClient:
        def __init__(self, key):
            self.checkout = type("C", (), {"sessions": Sessions()})()

    monkeypatch.setattr(stripe_gateway.stripe, "StripeClient", FakeClient)
    data = buy(client, package, "stripe")
    assert data["checkout_url"] == "https://checkout.stripe.com/x"
    item = created["line_items"][0]["price_data"]
    assert (item["currency"], item["unit_amount"]) == ("usd", 1000)  # cents
    assert created["client_reference_id"] == data["reference"]

    body = stripe_event()
    response = api_client.post(
        reverse("coins:payment-webhook", args=["stripe"]), data=body,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=stripe_signature("whsec_test", body))
    assert response.status_code == 200
    assert balances(user) == (1000, 400, 0)


# ---- bKash -----------------------------------------------------------------------------------


@pytest.fixture
def bdt_package():
    return CoinPackage.objects.create(name="BD", price_amount=Decimal("500.00"), currency="BDT",
                                      purchased_coins=1000, bonus_coins=50)


def script_bkash(monkeypatch, responses):
    calls = []

    def fake_post(self, path, body, token=None):
        calls.append((path, body))
        return responses[path]

    monkeypatch.setattr(BkashGateway, "_post", fake_post)
    return calls


GRANT = {"id_token": "tok", "statusCode": "0000"}


def test_bkash_checkout_and_callback(auth_client, bdt_package, monkeypatch, api_client, settings):
    settings.FRONTEND_BASE_URL = "https://app.example"
    client, user = auth_client()
    calls = script_bkash(monkeypatch, {
        "/tokenized/checkout/token/grant": GRANT,
        "/tokenized/checkout/create": {"statusCode": "0000", "paymentID": "TR001",
                                       "bkashURL": "https://pay.bka.sh/TR001"},
        "/tokenized/checkout/execute": {"statusCode": "0000", "transactionStatus": "Completed",
                                        "amount": "500.00", "currency": "BDT", "trxID": "TX1"}})
    data = buy(client, bdt_package, "bkash")
    assert data["checkout_url"] == "https://pay.bka.sh/TR001"
    create = next(body for path, body in calls if path.endswith("/create"))
    assert create["amount"] == "500.00" and create["merchantInvoiceNumber"] == data["reference"]
    assert balances(user) == (0, 300, 0)

    response = api_client.get(reverse("coins:bkash-callback"),
                              {"paymentID": "TR001", "status": "success"})
    assert response.status_code == 302
    assert response["Location"] == f"https://app.example/wallet?payment={data['reference']}&status=success"
    assert balances(user) == (1000, 350, 0)
    api_client.get(reverse("coins:bkash-callback"), {"paymentID": "TR001", "status": "success"})
    assert balances(user) == (1000, 350, 0)


def test_bkash_callback_when_the_customer_cancels(auth_client, bdt_package, monkeypatch,
                                                  api_client):
    client, user = auth_client()
    script_bkash(monkeypatch, {
        "/tokenized/checkout/token/grant": GRANT,
        "/tokenized/checkout/create": {"statusCode": "0000", "paymentID": "TR002",
                                       "bkashURL": "https://pay.bka.sh/TR002"}})
    data = buy(client, bdt_package, "bkash")
    response = api_client.get(reverse("coins:bkash-callback"),
                              {"paymentID": "TR002", "status": "cancel"})
    assert response["Location"].endswith(f"payment={data['reference']}&status=cancelled")
    assert balances(user) == (0, 300, 0)
    unknown = api_client.get(reverse("coins:bkash-callback"), {"paymentID": "zzz"})
    assert unknown.status_code == 302 and "unknown" in unknown["Location"]

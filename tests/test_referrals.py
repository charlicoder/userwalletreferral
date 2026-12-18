import pytest
from django.core import mail
from django.urls import reverse

from apps.coins.models import Wallet
from apps.referrals.models import Referral, ReferralReward, ReferralSettings
from apps.referrals.services import ensure_code, qualify, reward_registration
from apps.users.models import User

from .test_auth_api import PASSWORD, email_code

pytestmark = pytest.mark.django_db


def sign_up(client, email, code=None, ip="10.0.0.1", **headers):
    body = {"email": email, "password": PASSWORD}
    if code:
        body["referral_code"] = code
    client.post(reverse("users:register"), body, format="json", REMOTE_ADDR=ip, **headers)
    return client.post(reverse("users:verify-otp"), {"target": email, "code": email_code()},
                       format="json")


def promo(user):
    return Wallet.objects.get(user=user).promotional_balance


def referrer(auth_client):
    client, user = auth_client("ref@example.com")
    return client, user, ensure_code(user).code


def test_every_user_gets_a_unique_code_and_link(auth_client, settings):
    settings.FRONTEND_BASE_URL = "https://gaming-platform.com"
    client, user, code = referrer(auth_client)
    assert len(code) == 8
    data = client.get(reverse("referrals:link")).data
    assert data == {"code": code, "url": f"https://gaming-platform.com/register?ref={code}"}


def test_referrer_is_paid_when_the_new_user_verifies(auth_client, api_client):
    client, ref, code = referrer(auth_client)
    sign_up_response = api_client.post(reverse("users:register"), {
        "email": "friend@example.com", "password": PASSWORD, "referral_code": code.lower()},
        format="json")
    assert sign_up_response.status_code == 201
    referral = Referral.objects.get(referred__email="friend@example.com")
    assert referral.referrer == ref and referral.status == "registered"
    assert promo(ref) == 300  # nothing until the friend verifies
    api_client.post(reverse("users:verify-otp"),
                    {"target": "friend@example.com", "code": email_code()}, format="json")
    assert promo(ref) == 400
    referral.refresh_from_db()
    assert referral.status == "qualified"
    reward = ReferralReward.objects.get()
    assert (reward.kind, reward.amount) == ("registration", 100)


def test_the_bonus_is_paid_only_once(auth_client, api_client):
    _, ref, code = referrer(auth_client)
    sign_up(api_client, "friend@example.com", code)
    friend = User.objects.get(email="friend@example.com")
    qualify(friend)
    reward_registration(Referral.objects.get())
    assert promo(ref) == 400 and ReferralReward.objects.count() == 1


def test_the_bonus_amount_comes_from_the_admin_settings(auth_client, api_client):
    cfg = ReferralSettings.load()
    cfg.registration_bonus = 250
    cfg.save()
    _, ref, code = referrer(auth_client)
    sign_up(api_client, "friend@example.com", code)
    assert promo(ref) == 550


def test_campaign_switch_stops_rewards(auth_client, api_client):
    cfg = ReferralSettings.load()
    cfg.is_active = False
    cfg.save()
    _, ref, code = referrer(auth_client)
    sign_up(api_client, "friend@example.com", code)
    assert promo(ref) == 300 and not ReferralReward.objects.exists()
    assert Referral.objects.get().status == "qualified"


def test_unknown_codes_are_ignored_and_the_signup_still_works(api_client):
    response = sign_up(api_client, "friend@example.com", "ZZZZZZZZ")
    assert response.status_code == 200 and not Referral.objects.exists()


def test_a_user_cannot_refer_themselves(auth_client):
    _, user, code = referrer(auth_client)
    from apps.referrals.services import track_registration

    assert track_registration(user, code, None, "") is None


def test_many_signups_from_one_ip_are_held_for_review(auth_client, api_client):
    _, ref, code = referrer(auth_client)
    for i in range(4):
        mail.outbox.clear()
        sign_up(api_client, f"friend{i}@example.com", code, ip="9.9.9.9")
    flagged = Referral.objects.get(referred__email="friend3@example.com")
    assert flagged.review_status == "pending" and flagged.fraud_flags["same_ip"] == 4
    assert promo(ref) == 300 + 3 * 100  # the fourth is not paid yet

    flagged.review_status = "approved"
    flagged.save()
    reward_registration(flagged)
    assert promo(ref) == 300 + 4 * 100


def test_summary_history_and_rewards_endpoints(auth_client, api_client):
    client, _, code = referrer(auth_client)
    sign_up(api_client, "friend@example.com", code)
    summary = client.get(reverse("referrals:summary")).data
    assert summary["code"] == code
    assert (summary["total_referred"], summary["qualified"], summary["coins_earned"]) == (1, 1, 100)
    assert summary["registration_bonus"] == 100 and float(summary["commission_percent"]) == 10
    history = client.get(reverse("referrals:history")).data["results"]
    assert history[0]["referred"] == "f***@example.com" and history[0]["status"] == "qualified"
    rewards = client.get(reverse("referrals:rewards")).data["results"]
    assert [(r["kind"], r["amount"]) for r in rewards] == [("registration", 100)]

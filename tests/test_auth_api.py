import io

import pytest
from django.core import mail
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from apps.coins.models import Wallet
from apps.users import social
from apps.users.models import User
from apps.users.otp import LocalBackend

pytestmark = pytest.mark.django_db
PASSWORD = "Str0ng-pass-123"


def url(name):
    return reverse(f"users:{name}")


def email_code():
    import re

    return re.search(r"code is (\d{6})", mail.outbox[-1].body).group(1)


def register_by_email(client, email="new@example.com", **extra):
    return client.post(url("register"), {"email": email, "password": PASSWORD, **extra},
                       format="json")


def verified_user(client, email="new@example.com", **extra):
    register_by_email(client, email, **extra)
    response = client.post(url("verify-otp"), {"target": email, "code": email_code()},
                           format="json")
    assert response.status_code == 200, response.data
    return response.data


# ---- registration and verification ------------------------------------------------------


def test_register_by_email_creates_an_inactive_user_with_a_welcome_wallet(api_client):
    response = register_by_email(api_client)
    assert response.status_code == 201
    assert response.data["verification"]["sent_to"] == "n***@example.com"
    user = User.objects.get(email="new@example.com")
    assert not user.is_active
    assert Wallet.objects.get(user=user).promotional_balance == 300
    assert len(mail.outbox) == 1


def test_verifying_the_code_activates_the_account_and_returns_tokens(api_client):
    data = verified_user(api_client)
    assert {"access", "refresh", "user"} <= data.keys()
    assert User.objects.get(email="new@example.com").is_active
    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {data['access']}")
    assert api_client.get(url("profile")).data["email"] == "new@example.com"


def test_register_by_mobile_uses_the_sms_code(api_client):
    response = api_client.post(
        url("register"), {"mobile": "+880 1712-345678", "password": PASSWORD}, format="json")
    assert response.status_code == 201
    assert response.data["verification"]["channel"] == "sms"
    code = LocalBackend.last_code("+8801712345678")
    verify = api_client.post(url("verify-otp"), {"target": "+8801712345678", "code": code},
                             format="json")
    assert verify.status_code == 200
    assert User.objects.get(mobile="+8801712345678").is_mobile_verified


def test_registration_needs_exactly_one_identifier_and_a_strong_password(api_client):
    both = api_client.post(url("register"), {
        "email": "a@example.com", "mobile": "+8801712345678", "password": PASSWORD},
        format="json")
    none = api_client.post(url("register"), {"password": PASSWORD}, format="json")
    weak = api_client.post(url("register"), {"email": "a@example.com", "password": "12345678"},
                           format="json")
    bad_number = api_client.post(url("register"), {"mobile": "12345", "password": PASSWORD},
                                 format="json")
    assert [r.status_code for r in (both, none, weak, bad_number)] == [400, 400, 400, 400]
    assert both.data["error"]["code"] == "validation_error"
    assert User.objects.count() == 0


def test_a_verified_account_cannot_be_registered_again(api_client):
    verified_user(api_client)
    again = register_by_email(api_client)
    assert again.status_code == 409
    assert again.data["error"]["code"] == "account_exists"


def test_an_unverified_signup_can_be_restarted(api_client):
    register_by_email(api_client)
    assert register_by_email(api_client).status_code == 201
    assert User.objects.count() == 1 and len(mail.outbox) == 2


def test_wrong_codes_are_counted_and_lock_the_attempt(api_client):
    register_by_email(api_client)
    for left in (4, 3, 2, 1, 0):
        bad = api_client.post(url("verify-otp"), {"target": "new@example.com", "code": "000000"},
                              format="json")
        assert bad.data["error"]["details"]["attempts_left"] == left
    locked = api_client.post(url("verify-otp"), {"target": "new@example.com", "code": "000000"},
                             format="json")
    assert locked.data["error"]["code"] == "too_many_attempts"
    right = api_client.post(url("verify-otp"), {"target": "new@example.com",
                                                "code": email_code()}, format="json")
    assert right.status_code == 400  # the locked attempt cannot be used any more


def test_expired_code_is_rejected(api_client, settings):
    settings.OTP_TTL_SECONDS = -1
    register_by_email(api_client)
    response = api_client.post(url("verify-otp"), {"target": "new@example.com",
                                                   "code": email_code()}, format="json")
    assert response.data["error"]["code"] == "code_expired"


# ---- login, refresh, logout ------------------------------------------------------------------


def test_login_with_email_or_mobile(api_client):
    verified_user(api_client)
    ok = api_client.post(url("login"), {"identifier": "NEW@example.com", "password": PASSWORD},
                         format="json")
    assert ok.status_code == 200 and ok.data["user"]["email"] == "new@example.com"
    api_client.post(url("register"), {"mobile": "+8801712345678", "password": PASSWORD},
                    format="json")
    api_client.post(url("verify-otp"), {"target": "+8801712345678",
                                        "code": LocalBackend.last_code("+8801712345678")},
                    format="json")
    by_mobile = api_client.post(
        url("login"), {"identifier": "+880 1712 345678", "password": PASSWORD}, format="json")
    assert by_mobile.status_code == 200


def test_login_failures(api_client):
    register_by_email(api_client)
    unverified = api_client.post(url("login"), {"identifier": "new@example.com",
                                                "password": PASSWORD}, format="json")
    assert unverified.status_code == 403
    assert unverified.data["error"]["code"] == "account_not_verified"
    api_client.post(url("verify-otp"), {"target": "new@example.com", "code": email_code()},
                    format="json")
    wrong = api_client.post(url("login"), {"identifier": "new@example.com", "password": "nope"},
                            format="json")
    unknown = api_client.post(url("login"), {"identifier": "ghost@example.com",
                                             "password": "nope"}, format="json")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.data["error"]["message"] == unknown.data["error"]["message"]
    User.objects.update(is_active=False)
    off = api_client.post(url("login"), {"identifier": "new@example.com", "password": PASSWORD},
                          format="json")
    assert off.data["error"]["code"] == "account_deactivated"


def test_repeated_wrong_passwords_lock_the_login(api_client):
    verified_user(api_client)
    for _ in range(5):
        api_client.post(url("login"), {"identifier": "new@example.com", "password": "bad"},
                        format="json")
    locked = api_client.post(url("login"), {"identifier": "new@example.com",
                                            "password": PASSWORD}, format="json")
    assert locked.status_code == 429 and locked.data["error"]["code"] == "account_locked"


def test_refresh_rotates_and_logout_revokes(api_client):
    tokens = verified_user(api_client)
    rotated = api_client.post(url("refresh"), {"refresh": tokens["refresh"]}, format="json")
    assert rotated.status_code == 200 and rotated.data["refresh"] != tokens["refresh"]
    replay = api_client.post(url("refresh"), {"refresh": tokens["refresh"]}, format="json")
    assert replay.status_code == 401  # the rotated-out token is blacklisted

    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {rotated.data['access']}")
    assert api_client.post(url("logout"), {"refresh": rotated.data["refresh"]},
                           format="json").status_code == 204
    again = api_client.post(url("refresh"), {"refresh": rotated.data["refresh"]}, format="json")
    assert again.status_code == 401


def test_protected_endpoints_need_a_token(api_client):
    for name in ("profile", "wallet", "packages", "referral-link"):
        full = {"profile": "users:profile", "wallet": "coins:wallet",
                "packages": "coins:packages", "referral-link": "referrals:link"}[name]
        assert api_client.get(reverse(full)).status_code == 401


# ---- password reset ------------------------------------------------------------------------


def test_password_reset_flow_revokes_old_sessions(api_client):
    tokens = verified_user(api_client)
    mail.outbox.clear()
    assert api_client.post(url("password-reset"), {"identifier": "new@example.com"},
                           format="json").status_code == 202
    code = email_code()
    ghost = api_client.post(url("password-reset"), {"identifier": "ghost@example.com"},
                            format="json")
    assert ghost.status_code == 202 and len(mail.outbox) == 1  # nothing sent, same answer

    done = api_client.post(url("password-reset/confirm".replace("/", "-")), {
        "identifier": "new@example.com", "code": code, "new_password": "An0ther-pass-456"},
        format="json")
    assert done.status_code == 204
    assert api_client.post(url("refresh"), {"refresh": tokens["refresh"]},
                           format="json").status_code == 401
    assert api_client.post(url("login"), {"identifier": "new@example.com",
                                          "password": PASSWORD}, format="json").status_code == 401
    assert api_client.post(url("login"), {"identifier": "new@example.com",
                                          "password": "An0ther-pass-456"},
                           format="json").status_code == 200


# ---- social login ------------------------------------------------------------------------------


def fake_profile(monkeypatch, **overrides):
    profile = social.SocialProfile(**{
        "provider": "google-oauth2", "uid": "g-1", "email": "sam@gmail.com",
        "email_verified": True, "first_name": "Sam", "last_name": "Lee", **overrides})
    monkeypatch.setattr(social, "fetch_profile", lambda provider, token: profile)


def test_social_login_creates_an_active_user_with_a_wallet(api_client, monkeypatch):
    fake_profile(monkeypatch)
    first = api_client.post(url("social-login"), {"provider": "google", "token": "t"},
                            format="json")
    assert first.status_code == 200
    user = User.objects.get(email="sam@gmail.com")
    assert user.is_active and user.is_email_verified and not user.has_usable_password()
    assert user.profile.first_name == "Sam"
    assert Wallet.objects.get(user=user).total_balance == 300
    again = api_client.post(url("social-login"), {"provider": "google", "token": "t"},
                            format="json")
    assert again.data["user"]["id"] == first.data["user"]["id"]
    assert User.objects.count() == 1


def test_social_login_links_an_existing_verified_account(api_client, monkeypatch):
    verified_user(api_client, "sam@gmail.com")
    fake_profile(monkeypatch)
    response = api_client.post(url("social-login"), {"provider": "google", "token": "t"},
                               format="json")
    assert response.status_code == 200 and User.objects.count() == 1


def test_social_login_refuses_an_unverified_provider_email(api_client, monkeypatch):
    verified_user(api_client, "sam@gmail.com")
    fake_profile(monkeypatch, email_verified=False)
    response = api_client.post(url("social-login"), {"provider": "google", "token": "t"},
                               format="json")
    assert response.status_code == 400
    assert response.data["error"]["code"] == "email_not_verified"


def test_social_login_with_a_bad_token(api_client, monkeypatch):
    def reject(provider, token):
        raise social.SocialAuthError()

    monkeypatch.setattr(social, "fetch_profile", reject)
    response = api_client.post(url("social-login"), {"provider": "facebook", "token": "bad"},
                               format="json")
    assert response.status_code == 400
    assert response.data["error"]["code"] == "social_auth_failed"


# ---- profile ---------------------------------------------------------------------------------


def test_profile_update(auth_client):
    client, user = auth_client()
    response = client.patch(url("profile-update"), {
        "first_name": "Ayan", "last_name": "Rahman", "date_of_birth": "1998-04-02",
        "gender": "male", "country": "bd", "whatsapp_number": "+8801812345678",
        "telegram_handle": "@ayan"}, format="json")
    assert response.status_code == 200, response.data
    profile = response.data["user"]["profile"]
    assert profile["first_name"] == "Ayan" and profile["country"] == "BD"
    assert profile["whatsapp_number"] == "+8801812345678"
    assert response.data["pending_verification"] == []


def test_changing_email_needs_verification(auth_client):
    client, user = auth_client()
    mail.outbox.clear()
    response = client.patch(url("profile-update"), {"email": "changed@example.com"},
                            format="json")
    assert response.data["pending_verification"] == ["email"]
    user.refresh_from_db()
    assert user.email == "player@example.com"  # not applied yet
    verify = APIClient().post(url("verify-otp"), {
        "target": "changed@example.com", "code": email_code(), "purpose": "change_contact"},
        format="json")
    assert verify.status_code == 200
    user.refresh_from_db()
    assert user.email == "changed@example.com" and user.is_email_verified


def test_cannot_take_an_email_that_is_in_use(auth_client):
    client, _ = auth_client()
    auth_client("other@example.com")
    response = client.patch(url("profile-update"), {"email": "other@example.com"},
                            format="json")
    assert response.status_code == 409


def png(size=(10, 10), fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, fmt)
    buf.seek(0)
    buf.name = f"a.{fmt.lower()}"
    return buf


def test_avatar_upload_is_validated_and_reencoded(auth_client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    client, user = auth_client()
    ok = client.post(url("profile-avatar"), {"avatar": png()}, format="multipart")
    assert ok.status_code == 200
    assert ok.data["profile"]["avatar_url"].startswith("/users/media/avatars/")
    first = user.profile.__class__.objects.get(user=user).avatar.name
    client.post(url("profile-avatar"), {"avatar": png(fmt="JPEG")}, format="multipart")
    assert not (tmp_path / first).exists()  # the old file was removed

    fake = io.BytesIO(b"not an image")
    fake.name = "x.png"
    assert client.post(url("profile-avatar"), {"avatar": fake},
                       format="multipart").status_code == 400
    gif = io.BytesIO()
    Image.new("P", (5, 5)).save(gif, "GIF")
    gif.seek(0)
    gif.name = "a.gif"
    assert client.post(url("profile-avatar"), {"avatar": gif},
                       format="multipart").status_code == 400

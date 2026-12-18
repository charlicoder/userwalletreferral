import pytest
from django.apps import apps
from django.contrib import admin
from django.urls import reverse

LOCAL_APPS = {"core", "users", "coins", "referrals"}
MODELS = [m for m in apps.get_models() if m._meta.app_label in LOCAL_APPS]


def test_every_model_is_registered_in_the_admin():
    missing = [m.__name__ for m in MODELS if not admin.site.is_registered(m)]
    assert missing == []


@pytest.mark.django_db
@pytest.mark.parametrize("model", MODELS, ids=lambda m: f"{m._meta.app_label}.{m.__name__}")
def test_changelist_and_add_pages_render(admin_client, model):
    opts = model._meta
    url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
    assert admin_client.get(url, follow=True).status_code == 200
    add = reverse(f"admin:{opts.app_label}_{opts.model_name}_add")
    # read-only models answer 403 on "add"; editable ones render the form
    assert admin_client.get(add).status_code in (200, 403)


@pytest.mark.django_db
def test_admin_index_lists_every_app(admin_client):
    html = admin_client.get(reverse("admin:index")).content.decode()
    for label in ("AUTH", "COINS", "REFERRAL", "Core", "Groups"):
        assert label in html


@pytest.mark.django_db
def test_settings_pages_open_directly_and_are_created_on_first_visit(admin_client):
    from apps.coins.models import SpendingPolicy, TransferSettings
    from apps.referrals.models import ReferralSettings

    for model, expect in ((ReferralSettings, 100), (TransferSettings, 10), (SpendingPolicy, None)):
        opts = model._meta
        response = admin_client.get(reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist"),
                                    follow=True)
        assert response.status_code == 200
        assert model.objects.count() == 1
        if expect is not None:
            obj = model.objects.get()
            assert expect in (getattr(obj, "registration_bonus", None),
                              getattr(obj, "min_amount", None))
    assert SpendingPolicy.load().order == ["promotional", "winnings", "purchased"]
    assert ReferralSettings.load().commission_percent == 10


@pytest.mark.django_db
def test_user_can_be_created_from_the_admin(admin_client):
    response = admin_client.post(reverse("admin:users_user_add"), {
        "email": "new@example.com", "usable_password": "true",
        "password1": "Str0ng-pass-123", "password2": "Str0ng-pass-123",
        "profile-TOTAL_FORMS": "0", "profile-INITIAL_FORMS": "0",
    })
    assert response.status_code == 302, getattr(response, "context", None) and \
        response.context["adminform"].form.errors
    from apps.users.models import User

    assert User.objects.filter(email="new@example.com", mobile__isnull=True).exists()

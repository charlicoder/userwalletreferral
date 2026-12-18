import pytest
from django.core.cache import cache
from rest_framework.test import APIClient


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _no_resend_cooldown(settings):
    settings.OTP_RESEND_COOLDOWN_SECONDS = 0


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def auth_client(db):
    """(client, user): a verified user with a wallet, logged in with a JWT."""
    from rest_framework_simplejwt.tokens import RefreshToken

    from .factories import make_user

    def build(email="player@example.com", **extra):
        user = make_user(email, **extra)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
        return client, user

    return build

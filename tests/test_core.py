import pytest
from django.urls import reverse

from apps.core.exceptions import DomainError


def test_health_is_public(client):
    response = client.get(reverse("health"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readiness_checks_database_and_cache(client):
    response = client.get(reverse("readiness"))
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "cache": "ok"}


def test_correlation_id_is_echoed_when_valid(client):
    response = client.get(reverse("health"), headers={"X-Correlation-ID": "req-12345678"})
    assert response["X-Correlation-ID"] == "req-12345678"


def test_correlation_id_is_generated_when_missing_or_invalid(client):
    response = client.get(reverse("health"), headers={"X-Correlation-ID": "bad id!"})
    assert response["X-Correlation-ID"] != "bad id!"
    assert len(response["X-Correlation-ID"]) == 36


def test_error_envelope_shape(rf):
    from apps.core.exceptions import api_exception_handler

    exc = DomainError("Not enough coins.", code="insufficient_balance", details={"needed": 5})
    response = api_exception_handler(exc, {})
    assert response.status_code == 400
    assert response.data["error"] == {
        "code": "insufficient_balance",
        "message": "Not enough coins.",
        "details": {"needed": 5},
    }
    assert "correlation_id" in response.data


@pytest.mark.django_db
def test_openapi_schema_is_served(api_client):
    response = api_client.get(reverse("schema"))
    assert response.status_code == 200


def test_unauthenticated_api_defaults_to_401(api_client, settings):
    assert settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"] == [
        "rest_framework.permissions.IsAuthenticated"
    ]


@pytest.mark.parametrize(
    ("path", "target"),
    [("/admin", "/users/admin/"), ("/admin/", "/users/admin/"),
     ("/admin/login/", "/users/admin/login/")],
)
def test_admin_shortcut_redirects_to_users_admin(client, path, target):
    response = client.get(path)
    assert response.status_code == 302
    assert response["Location"] == target

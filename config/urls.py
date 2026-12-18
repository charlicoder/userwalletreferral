from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.core.views import health, readiness

API_V1 = "users/api/v1/"

urlpatterns = [
    path("users/admin/", admin.site.urls),
    path("users/health/", health, name="health"),
    path("users/ready/", readiness, name="readiness"),
    path(f"{API_V1}schema/", SpectacularAPIView.as_view(), name="schema"),
    path(f"{API_V1}docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger"),
    path(f"{API_V1}", include("apps.users.urls")),
    path(f"{API_V1}", include("apps.coins.urls")),
    path(f"{API_V1}", include("apps.referrals.urls")),
]

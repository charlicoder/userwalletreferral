from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@require_GET
def health(request):
    """Liveness: the process is up. Used by the ALB target group."""
    return JsonResponse({"status": "ok"})


@require_GET
def readiness(request):
    """Readiness: dependencies reachable. Never exposes error details."""
    checks = {}
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception:  # noqa: BLE001
        checks["database"] = "fail"
    try:
        cache.set("readiness-probe", "1", 5)
        checks["cache"] = "ok" if cache.get("readiness-probe") == "1" else "fail"
    except Exception:  # noqa: BLE001
        checks["cache"] = "fail"
    ok = all(v == "ok" for v in checks.values())
    return JsonResponse({"status": "ok" if ok else "degraded", "checks": checks},
                        status=200 if ok else 503)

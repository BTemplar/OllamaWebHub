from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, JsonResponse
from django_prometheus.exports import ExportToDjangoView


def health_view(request: HttpRequest) -> JsonResponse:
    """
    Liveness/readiness probe for reverse proxies and orchestrators.

    Checks database connectivity and a short cache round-trip.
    """
    status = {"status": "ok", "database": "ok", "cache": "ok"}
    http_status = 200

    try:
        connection.ensure_connection()
    except Exception as exc:
        status["status"] = "error"
        status["database"] = str(exc)
        http_status = 503

    try:
        probe_key = "healthcheck:probe"
        cache.set(probe_key, "1", timeout=5)
        if cache.get(probe_key) != "1":
            raise RuntimeError("cache read-back failed")
    except Exception as exc:
        status["status"] = "error"
        status["cache"] = str(exc)
        http_status = 503

    return JsonResponse(status, status=http_status)


def metrics_view(request: HttpRequest) -> HttpResponse:
    """
    Serve Prometheus metrics, optionally restricted by client IP in production.

    Args:
        request (HttpRequest): Current HTTP request.

    Returns:
        HttpResponse: Prometheus metrics payload or 403 when access is denied.
    """
    if not settings.DEBUG:
        client_ip = request.META.get("REMOTE_ADDR", "")
        allowed = settings.METRICS_ALLOWED_IPS
        if allowed and client_ip not in allowed:
            return HttpResponseForbidden("Metrics access denied")
    return ExportToDjangoView(request)

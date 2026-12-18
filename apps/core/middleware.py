import re

from .correlation import reset_correlation_id, set_correlation_id

HEADER = "X-Correlation-ID"
_VALID = re.compile(r"^[A-Za-z0-9\-_.]{8,64}$")


class CorrelationIdMiddleware:
    """Accepts a caller-supplied correlation id (if well formed) or makes one."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.headers.get(HEADER, "")
        token = set_correlation_id(incoming if _VALID.match(incoming) else None)
        try:
            from .correlation import get_correlation_id

            cid = get_correlation_id()
            request.correlation_id = cid
            response = self.get_response(request)
            response[HEADER] = cid
            return response
        finally:
            reset_correlation_id(token)

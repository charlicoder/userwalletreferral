"""One error shape for every endpoint:

    {"error": {"code": "insufficient_balance", "message": "...", "details": {...}},
     "correlation_id": "..."}
"""

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler

from .correlation import get_correlation_id


class DomainError(APIException):
    """Base for business-rule failures raised by services."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "domain_error"
    default_detail = "The request could not be completed."

    def __init__(self, message: str | None = None, *, code: str | None = None, details=None):
        super().__init__(detail=message or self.default_detail, code=code or self.default_code)
        self.error_code = code or self.default_code
        self.details = details or {}


class ConflictError(DomainError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"
    default_detail = "The request conflicts with the current state."


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, DomainError):
        code, message, details = exc.error_code, str(exc.detail), exc.details
    elif isinstance(response.data, dict) and "detail" in response.data:
        detail = response.data["detail"]
        code = getattr(detail, "code", None) or getattr(exc, "default_code", "error")
        message, details = str(detail), {}
    else:
        code, message, details = "validation_error", "Invalid input.", response.data

    response.data = {
        "error": {"code": code, "message": message, "details": details},
        "correlation_id": get_correlation_id(),
    }
    return response

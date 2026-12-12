"""Domain errors and the DRF handler that turns them into HTTP 400 responses.

Services raise plain Python exceptions (no HTTP knowledge in business logic);
this handler is the single place that maps them to API responses.
"""

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler


class DomainError(Exception):
    """A business rule was violated. Rendered as HTTP 400."""

    code = "domain_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InvalidTransition(DomainError):
    code = "invalid_transition"


class InsufficientBalance(DomainError):
    code = "insufficient_balance"


class ActiveSessionExists(DomainError):
    code = "active_session_exists"


def api_exception_handler(exc, context):
    if isinstance(exc, DomainError):
        return Response(
            {"error": exc.code, "detail": exc.message},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return exception_handler(exc, context)

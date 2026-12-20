"""Exception hierarchy: API-facing errors and engine-facing node errors."""
from __future__ import annotations


class RelayError(Exception):
    """An error that maps to an HTTP response."""

    status = 400
    code = "BAD_REQUEST"

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None, details=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.details = details


class NotFound(RelayError):
    status, code = 404, "NOT_FOUND"


class Conflict(RelayError):
    status, code = 409, "CONFLICT"


class Unauthorized(RelayError):
    status, code = 401, "UNAUTHORIZED"


class ValidationFailed(RelayError):
    status, code = 422, "VALIDATION_FAILED"


# --------------------------------------------------------------------------
# Engine errors (raised by node handlers, interpreted by the executor)
# --------------------------------------------------------------------------
class NodeError(Exception):
    """Base class for failures inside a node. Carries optional telemetry."""

    code = "NODE_ERROR"
    retryable = False

    def __init__(self, message: str, *, code: str | None = None,
                 tokens: tuple[int, int] = (0, 0), detail=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.tokens = tokens
        self.detail = detail


class TransientError(NodeError):
    """Timeouts, 5xx, connection problems: worth retrying with backoff."""

    code = "TRANSIENT_ERROR"
    retryable = True


class PermanentError(NodeError):
    code = "PERMANENT_ERROR"


class TemplateError(PermanentError):
    code = "TEMPLATE_ERROR"


class SchemaViolation(PermanentError):
    code = "SCHEMA_VIOLATION"


class ApprovalRequired(PermanentError):
    code = "APPROVAL_REQUIRED"


class LeaseLost(Exception):
    """This worker no longer owns the job (fencing check failed)."""


class SimulatedCrash(BaseException):
    """Fault injection in tests. BaseException so nothing swallows it."""
